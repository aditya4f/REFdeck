"""Pure-Python binary image signature, structural, and dimension validation."""

from __future__ import annotations

from dataclasses import dataclass
import struct
import threading
import warnings
import zlib
from pathlib import Path

from refdeck.config import (
    FORMAT_TO_EXTENSION,
    RefdeckConfig,
    get_rename_enabled,
)
from refdeck.multipart import ParsedUploadPart
from refdeck.naming import resolve_target_stem
from refdeck.security import sanitize_display_filename
from refdeck.storage import (
    ReferenceFile,
    StorageFullError,
    StorageManager,
    StorageUnavailableError,
)

try:
    from PIL import Image as _PILImage
    from PIL import ImageFile as _PILImageFile
    from PIL import UnidentifiedImageError as _PILUnidentifiedImageError
except ImportError:  # Optional extra defense-in-depth when Pillow is present.
    _PILImage = None
    _PILImageFile = None
    _PILUnidentifiedImageError = OSError

_PIL_GLOBAL_LOCK = threading.Lock()

_PNG_ALLOWED_BIT_DEPTHS: dict[int, frozenset[int]] = {
    0: frozenset({1, 2, 4, 8, 16}),
    2: frozenset({8, 16}),
    3: frozenset({1, 2, 4, 8}),
    4: frozenset({8, 16}),
    6: frozenset({8, 16}),
}
_PNG_SAMPLES_PER_PIXEL: dict[int, int] = {
    0: 1,
    2: 3,
    3: 1,
    4: 2,
    6: 4,
}
_MAX_PNG_CHUNKS = 4096
_MAX_PNG_DECOMPRESSED_BYTES = 320 * 1024 * 1024
_MAX_ANIMATED_FRAMES = 1000
_ARCHIVE_SIGNATURES: tuple[tuple[int, bytes, str], ...] = (
    (0, b"PK\x03\x04", "ZIP"),
    (0, b"PK\x05\x06", "ZIP"),
    (0, b"PK\x07\x08", "ZIP"),
    (0, b"Rar!\x1a\x07", "RAR"),
    (0, b"7z\xbc\xaf\x27\x1c", "7Z"),
    (0, b"\x1f\x8b\x08", "GZIP"),
    (0, b"BZh", "BZIP2"),
    (0, b"\xfd7zXZ\x00", "XZ"),
    (0, b"\x28\xb5\x2f\xfd", "ZSTD"),
    (0, b"MSCF", "CAB"),
    (257, b"ustar", "TAR"),
)
_ADAM7_PASSES: tuple[tuple[int, int, int, int], ...] = (
    (0, 0, 8, 8),
    (4, 0, 8, 8),
    (0, 4, 4, 8),
    (2, 0, 4, 4),
    (0, 2, 2, 4),
    (1, 0, 2, 2),
    (0, 1, 1, 2),
)


class UploadError(Exception):
    """Base exception for upload validation and processing failures."""

    status_code: int = 400


class UploadTooLargeError(UploadError):
    """Raised when an uploaded image exceeds configured size limits."""

    status_code = 413


class UnsupportedMediaError(UploadError):
    """Raised when an uploaded file is not a supported image format."""

    status_code = 415


class UploadValidationError(UploadError):
    """Raised when an uploaded file is empty, malformed, or unsafe."""

    status_code = 400


@dataclass(frozen=True)
class UploadItemError:
    """Per-file failure entry for upload batch reporting."""

    original_name: str
    error: str
    status_code: int


@dataclass(frozen=True)
class UploadBatchResult:
    """Combined outcome of processing one or more uploaded files."""

    uploaded: list[ReferenceFile]
    errors: list[UploadItemError]


def _check_dimensions(width: int, height: int, config: RefdeckConfig) -> None:
    """Reject unreasonable dimensions or decompression-bomb pixel counts."""
    if width < 1 or height < 1:
        raise UploadValidationError("Invalid image dimensions.")
    if width > config.max_image_width or height > config.max_image_height:
        raise UploadValidationError(
            f"Image dimensions exceed maximum allowed {config.max_image_width}x{config.max_image_height}."
        )
    if width * height > config.max_image_pixels:
        raise UploadValidationError("Image pixel count exceeds safety limit.")


def _expected_png_raw_bytes(
    width: int,
    height: int,
    bit_depth: int,
    color_type: int,
    interlace: int,
) -> int:
    """Compute exact uncompressed scanline byte length for PNG IDAT payload."""
    bpp = _PNG_SAMPLES_PER_PIXEL[color_type] * bit_depth
    if interlace == 0:
        row_bytes = (width * bpp + 7) // 8
        return height * (1 + row_bytes)

    total = 0
    for x0, y0, x_step, y_step in _ADAM7_PASSES:
        pass_w = (width - x0 + x_step - 1) // x_step if width > x0 else 0
        pass_h = (height - y0 + y_step - 1) // y_step if height > y0 else 0
        if pass_w > 0 and pass_h > 0:
            total += pass_h * (1 + (pass_w * bpp + 7) // 8)
    return total


def _validate_png_stream(file_path: Path, config: RefdeckConfig) -> None:
    """Validate PNG signature, chunk CRCs, IHDR bounds, IDAT zlib stream, and IEND."""
    file_size = file_path.stat().st_size
    with open(file_path, "rb") as fh:
        sig = fh.read(8)
        if sig != b"\x89PNG\r\n\x1a\n":
            raise UnsupportedMediaError("Invalid PNG signature.")

        pos = 8
        chunk_count = 0
        saw_ihdr = False
        saw_idat = False
        saw_iend = False
        expected_raw_bytes = 0
        decompressed_bytes = 0
        decomp = zlib.decompressobj()

        while pos < file_size:
            chunk_count += 1
            if chunk_count > _MAX_PNG_CHUNKS:
                raise UploadValidationError("PNG exceeds maximum chunk safety limit.")
            hdr = fh.read(8)
            if len(hdr) != 8:
                raise UploadValidationError("Truncated PNG chunk header.")
            length, chunk_type = struct.unpack(">I4s", hdr)
            pos += 8
            if length > config.effective_max_file_size_bytes or pos + length + 4 > file_size:
                raise UploadValidationError("Truncated or oversized PNG chunk.")

            # Stream huge IDAT chunks cleanly in bounded slices or read regular chunks.
            if chunk_type == b"IDAT":
                if not saw_ihdr:
                    raise UploadValidationError("PNG missing IHDR before IDAT.")
                saw_idat = True
                crc_calc = zlib.crc32(chunk_type)
                remaining = length
                while remaining > 0:
                    piece = fh.read(min(65536, remaining))
                    if not piece:
                        raise UploadValidationError("Truncated PNG IDAT chunk.")
                    crc_calc = zlib.crc32(piece, crc_calc)
                    remaining -= len(piece)
                    pos += len(piece)

                    pending = piece
                    while pending:
                        try:
                            out = decomp.decompress(pending, 65536)
                        except zlib.error as exc:
                            raise UploadValidationError("Corrupted PNG image stream.") from exc
                        decompressed_bytes += len(out)
                        if decompressed_bytes > expected_raw_bytes:
                            raise UploadValidationError("PNG exceeds decompression safety limits.")
                        pending = decomp.unconsumed_tail
                crc_bytes = fh.read(4)
                if len(crc_bytes) != 4:
                    raise UploadValidationError("Truncated PNG chunk CRC.")
                pos += 4
                stored_crc = struct.unpack(">I", crc_bytes)[0]
                if (crc_calc & 0xFFFFFFFF) != stored_crc:
                    raise UploadValidationError("Corrupted PNG chunk CRC.")
                continue

            data = fh.read(length)
            crc_bytes = fh.read(4)
            if len(data) != length or len(crc_bytes) != 4:
                raise UploadValidationError("Truncated PNG chunk payload.")
            pos += length + 4
            stored_crc = struct.unpack(">I", crc_bytes)[0]
            if (zlib.crc32(chunk_type + data) & 0xFFFFFFFF) != stored_crc:
                raise UploadValidationError("Corrupted PNG chunk CRC.")

            if not saw_ihdr:
                if chunk_type != b"IHDR" or length != 13:
                    raise UploadValidationError("Invalid PNG IHDR chunk.")
                (
                    width,
                    height,
                    bit_depth,
                    color_type,
                    compression,
                    filter_method,
                    interlace,
                ) = struct.unpack(">IIBBBBB", data)
                _check_dimensions(width, height, config)
                if (
                    color_type not in _PNG_ALLOWED_BIT_DEPTHS
                    or bit_depth not in _PNG_ALLOWED_BIT_DEPTHS[color_type]
                    or compression != 0
                    or filter_method != 0
                    or interlace not in (0, 1)
                ):
                    raise UploadValidationError("Invalid PNG header parameters.")
                expected_raw_bytes = _expected_png_raw_bytes(
                    width, height, bit_depth, color_type, interlace
                )
                max_allowed_raw = min(
                    config.max_image_pixels * 8 + config.max_image_height,
                    _MAX_PNG_DECOMPRESSED_BYTES,
                )
                if expected_raw_bytes > max_allowed_raw:
                    raise UploadValidationError("PNG decoded payload exceeds safety limits.")
                saw_ihdr = True
            elif chunk_type == b"IEND":
                if length != 0:
                    raise UploadValidationError("Invalid PNG IEND chunk.")
                saw_iend = True
                break

        if not (saw_ihdr and saw_idat and saw_iend):
            raise UploadValidationError("Incomplete or truncated PNG image.")

        try:
            tail = decomp.flush()
        except zlib.error as exc:
            raise UploadValidationError("Corrupted PNG zlib trailer.") from exc
        decompressed_bytes += len(tail)
        if not decomp.eof or decompressed_bytes != expected_raw_bytes:
            raise UploadValidationError("Truncated or malformed PNG pixel data.")


def _validate_jpeg_file(file_path: Path, config: RefdeckConfig) -> None:
    """Validate JPEG marker segments, SOF dimensions, SOS scan, and EOI marker."""
    data = file_path.read_bytes()
    n = len(data)
    if n < 3 or data[:3] != b"\xff\xd8\xff":
        raise UnsupportedMediaError("Invalid JPEG signature.")
    if n < 4:
        raise UploadValidationError("Truncated JPEG image.")

    sof_markers = {
        0xC0, 0xC1, 0xC2, 0xC3,
        0xC5, 0xC6, 0xC7,
        0xC9, 0xCA, 0xCB,
        0xCD, 0xCE, 0xCF,
    }
    standalone_markers = {0x01, 0xD0, 0xD1, 0xD2, 0xD3, 0xD4, 0xD5, 0xD6, 0xD7, 0xD8, 0xD9}

    pos = 2
    saw_sof = False
    saw_sos = False
    saw_eoi = False

    while pos < n:
        if data[pos] != 0xFF:
            raise UploadValidationError("Malformed JPEG marker structure.")
        while pos < n and data[pos] == 0xFF:
            pos += 1
        if pos >= n:
            raise UploadValidationError("Truncated JPEG marker.")
        marker = data[pos]
        pos += 1

        if marker == 0x00:
            continue
        if marker == 0xD9:  # EOI
            saw_eoi = True
            break
        if marker in standalone_markers:
            if marker == 0xD8:
                raise UploadValidationError("Unexpected JPEG SOI marker.")
            continue

        if pos + 2 > n:
            raise UploadValidationError("Truncated JPEG segment length.")
        seg_len = struct.unpack(">H", data[pos : pos + 2])[0]
        if seg_len < 2 or pos + seg_len > n:
            raise UploadValidationError("Invalid or truncated JPEG segment.")

        if marker in sof_markers:
            if seg_len < 8:
                raise UploadValidationError("Invalid JPEG SOF frame header.")
            precision, height, width, components = struct.unpack(
                ">BHHB", data[pos + 2 : pos + 8]
            )
            if precision not in (8, 12, 16) or components not in (1, 3, 4):
                raise UploadValidationError("Unsupported JPEG frame encoding.")
            if seg_len != 8 + 3 * components:
                raise UploadValidationError("Invalid JPEG SOF component table.")
            _check_dimensions(width, height, config)
            saw_sof = True

        pos += seg_len

        if marker == 0xDA:  # Start of Scan -> scan entropy-coded stream for next marker
            saw_sos = True
            while pos < n:
                ff_idx = data.find(b"\xff", pos)
                if ff_idx == -1 or ff_idx + 1 >= n:
                    raise UploadValidationError("Truncated JPEG image stream.")
                pos = ff_idx + 1
                while pos < n and data[pos] == 0xFF:
                    pos += 1
                if pos >= n:
                    raise UploadValidationError("Truncated JPEG image stream.")
                scan_marker = data[pos]
                if scan_marker == 0x00 or (0xD0 <= scan_marker <= 0xD7):
                    pos += 1
                    continue
                if scan_marker == 0xD9:
                    saw_eoi = True
                    pos += 1
                    break
                # Progressive JPEG or multi-scan marker: step back to 0xFF and parse normally.
                pos = ff_idx
                break
            if saw_eoi:
                break

    if not (saw_sof and saw_sos and saw_eoi):
        raise UploadValidationError("Incomplete or truncated JPEG image.")


def _validate_gif_file(file_path: Path, config: RefdeckConfig) -> None:
    """Validate GIF87a/89a header, screen dimensions, blocks, and trailer."""
    data = file_path.read_bytes()
    n = len(data)
    if n < 6 or data[:6] not in (b"GIF87a", b"GIF89a"):
        raise UnsupportedMediaError("Invalid GIF signature.")
    if n < 14:
        raise UploadValidationError("Truncated GIF image.")

    width, height, packed = struct.unpack("<HHB", data[6:11])
    _check_dimensions(width, height, config)
    pos = 13
    if packed & 0x80:
        gct_size = 3 * (1 << ((packed & 0x07) + 1))
        pos += gct_size
        if pos > n:
            raise UploadValidationError("Truncated GIF global color table.")

    def skip_subblocks(offset: int) -> int:
        while True:
            if offset >= n:
                raise UploadValidationError("Truncated GIF data sub-block.")
            sub_len = data[offset]
            offset += 1
            if sub_len == 0:
                return offset
            offset += sub_len
            if offset > n:
                raise UploadValidationError("Truncated GIF sub-block payload.")

    saw_image = False
    saw_trailer = False
    frame_count = 0
    total_pixels = 0
    max_total_pixels = config.max_image_pixels * 8
    while pos < n:
        intro = data[pos]
        pos += 1
        if intro == 0x3B:  # Trailer
            saw_trailer = True
            break
        if intro == 0x21:  # Extension
            if pos >= n:
                raise UploadValidationError("Truncated GIF extension block.")
            pos += 1  # extension label
            pos = skip_subblocks(pos)
        elif intro == 0x2C:  # Image Descriptor
            if pos + 10 > n:
                raise UploadValidationError("Truncated GIF image descriptor.")
            _left, _top, img_w, img_h, img_packed = struct.unpack(
                "<HHHHB", data[pos : pos + 9]
            )
            _check_dimensions(img_w, img_h, config)
            frame_count += 1
            total_pixels += img_w * img_h
            if frame_count > _MAX_ANIMATED_FRAMES or total_pixels > max_total_pixels:
                raise UploadValidationError("GIF animation exceeds frame/pixel safety limits.")
            pos += 9
            if img_packed & 0x80:
                lct_size = 3 * (1 << ((img_packed & 0x07) + 1))
                pos += lct_size
                if pos > n:
                    raise UploadValidationError("Truncated GIF local color table.")
            if pos >= n:
                raise UploadValidationError("Truncated GIF LZW minimum code size.")
            lzw_min = data[pos]
            if lzw_min < 2 or lzw_min > 12:
                raise UploadValidationError("Invalid GIF LZW code size.")
            pos += 1
            pos = skip_subblocks(pos)
            saw_image = True
        else:
            raise UploadValidationError("Invalid GIF block marker.")

    if not (saw_image and saw_trailer):
        raise UploadValidationError("Incomplete or truncated GIF image.")


def _validate_bmp_file(file_path: Path, config: RefdeckConfig) -> None:
    """Validate BMP header, DIB parameters, dimensions, and pixel byte bounds."""
    data = file_path.read_bytes()
    n = len(data)
    if n < 2 or data[:2] != b"BM":
        raise UnsupportedMediaError("Invalid BMP signature.")
    if n < 26:
        raise UploadValidationError("Truncated BMP image.")

    _bf_size, _r1, _r2, bf_off_bits = struct.unpack("<IHHI", data[2:14])
    dib_size = struct.unpack("<I", data[14:18])[0]
    if bf_off_bits < 14 + dib_size or bf_off_bits > n:
        raise UploadValidationError("Invalid or truncated BMP header offset.")

    if dib_size == 12:
        if n < 26:
            raise UploadValidationError("Truncated BMP core header.")
        width, height, planes, bpp = struct.unpack("<HHHH", data[18:26])
        compression = 0
    elif dib_size in (40, 52, 56, 64, 108, 124) and n >= 14 + dib_size:
        width, height, planes, bpp, compression = struct.unpack("<iiHHI", data[18:34])
    else:
        raise UploadValidationError("Unsupported or malformed BMP DIB header.")

    abs_h = abs(height)
    _check_dimensions(width, abs_h, config)
    if planes != 1 or bpp not in (1, 4, 8, 16, 24, 32):
        raise UploadValidationError("Invalid BMP plane or bit-depth parameters.")

    if compression == 0:
        row_bytes = ((width * bpp + 31) // 32) * 4
        if n < bf_off_bits + row_bytes * abs_h:
            raise UploadValidationError("Truncated BMP pixel payload.")


def _validate_webp_file(file_path: Path, config: RefdeckConfig) -> None:
    """Validate WEBP RIFF container bounds, subchunks, and frame dimensions."""
    data = file_path.read_bytes()
    n = len(data)
    if n < 12 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise UnsupportedMediaError("Invalid WEBP signature.")
    if n < 20:
        raise UploadValidationError("Truncated WEBP image.")

    riff_size = struct.unpack("<I", data[4:8])[0]
    riff_end = 8 + riff_size
    if riff_size < 12 or riff_end > n:
        raise UploadValidationError("Truncated or malformed WEBP RIFF container.")

    pos = 12
    saw_frame = False
    anmf_count = 0
    total_anmf_pixels = 0
    max_total_pixels = config.max_image_pixels * 8
    while pos < riff_end:
        if pos + 8 > riff_end:
            raise UploadValidationError("Truncated WEBP subchunk header.")
        fourcc = data[pos : pos + 4]
        chunk_size = struct.unpack("<I", data[pos + 4 : pos + 8])[0]
        pos += 8
        if pos + chunk_size > riff_end:
            raise UploadValidationError("Truncated WEBP subchunk payload.")
        chunk = data[pos : pos + chunk_size]

        if fourcc == b"VP8 ":
            if chunk_size < 10 or chunk[3:6] != b"\x9d\x01\x2a":
                raise UploadValidationError("Invalid WEBP VP8 bitstream.")
            raw_w, raw_h = struct.unpack("<HH", chunk[6:10])
            _check_dimensions(raw_w & 0x3FFF, raw_h & 0x3FFF, config)
            saw_frame = True
        elif fourcc == b"VP8L":
            if chunk_size < 5 or chunk[0] != 0x2F:
                raise UploadValidationError("Invalid WEBP VP8L bitstream.")
            bits = struct.unpack("<I", chunk[1:5])[0]
            _check_dimensions((bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1, config)
            saw_frame = True
        elif fourcc == b"VP8X":
            if chunk_size < 10:
                raise UploadValidationError("Invalid WEBP VP8X header.")
            w_m1 = int.from_bytes(chunk[4:7], "little")
            h_m1 = int.from_bytes(chunk[7:10], "little")
            _check_dimensions(w_m1 + 1, h_m1 + 1, config)
        elif fourcc == b"ANMF":
            if chunk_size < 16:
                raise UploadValidationError("Invalid WEBP ANMF frame.")
            anmf_w = int.from_bytes(chunk[6:9], "little") + 1
            anmf_h = int.from_bytes(chunk[9:12], "little") + 1
            _check_dimensions(anmf_w, anmf_h, config)
            anmf_count += 1
            total_anmf_pixels += anmf_w * anmf_h
            if anmf_count > _MAX_ANIMATED_FRAMES or total_anmf_pixels > max_total_pixels:
                raise UploadValidationError("WEBP animation exceeds frame/pixel safety limits.")
            saw_frame = True

        pos += chunk_size + (chunk_size & 1)

    if not saw_frame:
        raise UploadValidationError("WEBP container missing valid image frame.")


def _sniff_format(header: bytes) -> str:
    """Identify image format strictly from magic bytes and block archive payloads."""
    for offset, sig, archive_kind in _ARCHIVE_SIGNATURES:
        end = offset + len(sig)
        if len(header) >= end and header[offset:end] == sig:
            raise UnsupportedMediaError(
                f"Archive files ({archive_kind}) are not permitted. Only PNG, JPG, WEBP, GIF, and BMP images are allowed."
            )
    if len(header) >= 8 and header[:8] == b"\x89PNG\r\n\x1a\n":
        return "PNG"
    if len(header) >= 3 and header[:3] == b"\xff\xd8\xff":
        return "JPEG"
    if len(header) >= 6 and header[:6] in (b"GIF87a", b"GIF89a"):
        return "GIF"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "WEBP"
    if len(header) >= 2 and header[:2] == b"BM":
        return "BMP"
    raise UnsupportedMediaError(
        "Unsupported file format. Only PNG, JPG, WEBP, GIF, and BMP images are allowed."
    )


def _optional_pillow_verify(
    file_path: Path, expected_format: str, config: RefdeckConfig
) -> None:
    """Run Pillow verification as an extra defense-in-depth check when installed."""
    if _PILImage is None or _PILImageFile is None:
        return

    allowed_list = sorted(config.allowed_formats)
    with _PIL_GLOBAL_LOCK:
        previous_max_pixels = _PILImage.MAX_IMAGE_PIXELS
        previous_truncated = _PILImageFile.LOAD_TRUNCATED_IMAGES
        _PILImage.MAX_IMAGE_PIXELS = config.max_image_pixels
        _PILImageFile.LOAD_TRUNCATED_IMAGES = False
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", _PILImage.DecompressionBombWarning)
                with _PILImage.open(file_path, formats=allowed_list) as img:
                    if img.format != expected_format:
                        raise UnsupportedMediaError("Image contents do not match format.")
                    _check_dimensions(img.width, img.height, config)
                    img.verify()
                with _PILImage.open(file_path, formats=allowed_list) as img:
                    if img.format != expected_format:
                        raise UnsupportedMediaError("Image contents do not match format.")
                    _check_dimensions(img.width, img.height, config)
                    img.load()
        except UploadError:
            raise
        except (_PILImage.DecompressionBombError, _PILImage.DecompressionBombWarning) as exc:
            raise UploadValidationError("Image exceeds decompression safety limits.") from exc
        except (_PILUnidentifiedImageError, OSError, ValueError, SyntaxError, EOFError) as exc:
            raise UploadValidationError("Malformed or corrupted image file.") from exc
        finally:
            _PILImage.MAX_IMAGE_PIXELS = previous_max_pixels
            _PILImageFile.LOAD_TRUNCATED_IMAGES = previous_truncated


def validate_image_file(file_path: Path, config: RefdeckConfig) -> str:
    """Validate binary magic bytes, dimensions, structural integrity, and optional Pillow decode."""
    try:
        with open(file_path, "rb") as fh:
            header = fh.read(512)
    except OSError as exc:
        raise UploadValidationError("Unable to inspect uploaded file.") from exc

    if not header:
        raise UploadValidationError("Uploaded file is empty.")

    detected_format = _sniff_format(header)
    if detected_format not in config.allowed_formats:
        raise UnsupportedMediaError("Unsupported image format.")

    if detected_format == "PNG":
        _validate_png_stream(file_path, config)
    elif detected_format == "JPEG":
        _validate_jpeg_file(file_path, config)
    elif detected_format == "GIF":
        _validate_gif_file(file_path, config)
    elif detected_format == "BMP":
        _validate_bmp_file(file_path, config)
    elif detected_format == "WEBP":
        _validate_webp_file(file_path, config)

    _optional_pillow_verify(file_path, detected_format, config)
    return detected_format


class UploadProcessor:
    """Coordinates bounded, validated, concurrent-safe image uploads."""

    def __init__(self, storage: StorageManager, config: RefdeckConfig) -> None:
        self.storage = storage
        self.config = config
        self._semaphore = threading.Semaphore(config.max_concurrent_uploads)

    def process_parsed_parts(self, parts: list[ParsedUploadPart]) -> UploadBatchResult:
        """Validate streamed temporary upload parts and commit valid images to `refds/`."""
        max_files = self.config.effective_max_files_per_request
        if not parts:
            raise UploadValidationError("No image files provided.")
        if len(parts) > max_files:
            raise UploadValidationError(
                f"Too many files in one request (maximum {max_files})."
            )

        uploaded: list[ReferenceFile] = []
        errors: list[UploadItemError] = []

        with self._semaphore:
            for part in parts:
                label = sanitize_display_filename(part.filename)
                temp_path = part.temp_path
                try:
                    if part.oversized:
                        raise UploadTooLargeError(
                            part.error_message or "File exceeds maximum allowed size."
                        )
                    if temp_path is None or part.size_bytes == 0:
                        raise UploadValidationError("Uploaded file is empty.")

                    fmt = validate_image_file(temp_path, self.config)
                    extension = FORMAT_TO_EXTENSION[fmt]
                    rename_enabled = (
                        self.config.rename_enabled
                        if self.config.rename_enabled is not None
                        else get_rename_enabled()
                    )
                    preferred_stem = resolve_target_stem(
                        part.filename,
                        rename_enabled=rename_enabled,
                    )
                    ref = self.storage.commit_temp_file(
                        temp_path,
                        extension,
                        preferred_stem=preferred_stem,
                    )
                    temp_path = None
                    uploaded.append(ref)
                except UploadError as exc:
                    errors.append(
                        UploadItemError(
                            original_name=label,
                            error=str(exc),
                            status_code=exc.status_code,
                        )
                    )
                except StorageFullError:
                    errors.append(
                        UploadItemError(
                            original_name=label,
                            error="Insufficient disk space to save image.",
                            status_code=507,
                        )
                    )
                except StorageUnavailableError:
                    errors.append(
                        UploadItemError(
                            original_name=label,
                            error="Storage directory is currently unavailable.",
                            status_code=503,
                        )
                    )
                finally:
                    if temp_path is not None:
                        self.storage.discard_temp_file(temp_path)

        return UploadBatchResult(uploaded=uploaded, errors=errors)
