"""Pure-Python file signature, structural, dimension, document, and safe ZIP validation."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import mmap
import os
from pathlib import Path, PurePosixPath
import re
import struct
import threading
from typing import Iterator
import warnings
import xml.etree.ElementTree as ET
import zipfile
import zlib

from refdeck.config import (
    FORMAT_TO_EXTENSION,
    RefdeckConfig,
    UPLOAD_READ_CHUNK_SIZE,
    get_rename_enabled,
    load_user_settings,
)
from refdeck.multipart import ParsedUploadPart
from refdeck.naming import resolve_target_stem
from refdeck.security import sanitize_display_filename
from refdeck.storage import (
    ReferenceFile,
    StorageError,
    StorageFullError,
    StorageManager,
    StorageUnavailableError,
    compute_file_sha256,
    validate_group_name,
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
_MAX_SVG_NODES = 10_000
_DISALLOWED_SVG_TAGS = frozenset(
    {
        "script",
        "foreignobject",
        "iframe",
        "object",
        "embed",
        "applet",
        "meta",
        "link",
        "base",
        "html",
        "body",
        "form",
        "input",
    }
)
_SVG_DANGEROUS_PREPARSE_RE = re.compile(
    rb"<!\s*(?:DOCTYPE|ENTITY|ELEMENT|ATTLIST)|<\?\s*xml-stylesheet",
    re.IGNORECASE,
)
_SVG_UNSAFE_URI_RE = re.compile(
    r"(?:javascript|vbscript|data\s*:\s*text/html|data\s*:\s*application/|expression\s*\()",
    re.IGNORECASE,
)
_SVG_EXTERNAL_CSS_RE = re.compile(r"(?:@import|url\s*\(\s*['\"]?\s*https?:)", re.IGNORECASE)
_PDF_MAGIC_RE = re.compile(rb"^%PDF-[12]\.[0-9]")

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
class DuplicateReferenceInfo:
    """Details about an uploaded file skipped by SHA-256 duplicate detection."""

    original_name: str
    existing: ReferenceFile


@dataclass(frozen=True)
class UploadBatchResult:
    """Combined outcome of processing one or more uploaded files."""

    uploaded: list[ReferenceFile]
    errors: list[UploadItemError]
    duplicates: list[DuplicateReferenceInfo] = field(default_factory=list)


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


@contextmanager
def _mapped_file(file_path: Path) -> Iterator[bytes | mmap.mmap]:
    """Expose file bytes via a read-only memory map (bytes fallback).

    Validators index/slice/find on the result exactly like `bytes`, but large
    uploads are paged in by the OS instead of copied into Python memory, which
    matters with several concurrent uploads on low-memory Termux devices.
    """
    with open(file_path, "rb") as fh:
        size = os.fstat(fh.fileno()).st_size
        if size == 0:
            yield b""
            return
        try:
            mapped = mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ)
        except (OSError, ValueError):
            yield fh.read()
            return
        try:
            yield mapped
        finally:
            mapped.close()


def _validate_jpeg_file(file_path: Path, config: RefdeckConfig) -> None:
    """Validate JPEG marker segments, SOF dimensions, SOS scan, and EOI marker."""
    with _mapped_file(file_path) as data:
        _validate_jpeg_data(data, config)


def _validate_jpeg_data(data, config: RefdeckConfig) -> None:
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
    with _mapped_file(file_path) as data:
        _validate_gif_data(data, config)


def _validate_gif_data(data, config: RefdeckConfig) -> None:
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
    with _mapped_file(file_path) as data:
        _validate_bmp_data(data, config)


def _validate_bmp_data(data, config: RefdeckConfig) -> None:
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
    with _mapped_file(file_path) as data:
        _validate_webp_data(data, config)


def _validate_webp_data(data, config: RefdeckConfig) -> None:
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
        # Only the first 12 header bytes are inspected; avoid copying whole frames.
        chunk = data[pos : pos + min(chunk_size, 64)]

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


def _client_ext(filename: str | None) -> str:
    if not filename:
        return ""
    dot = filename.rfind(".")
    return filename[dot:].lower() if dot != -1 else ""


def _validate_pdf_file(file_path: Path) -> None:
    """Validate PDF signature, bounded object markers, and %%EOF trailer."""
    size = file_path.stat().st_size
    if size < 16:
        raise UploadValidationError("Truncated or malformed PDF document.")
    with open(file_path, "rb") as fh:
        head = fh.read(min(size, 4096))
        if _PDF_MAGIC_RE.match(head) is None:
            raise UnsupportedMediaError("Invalid PDF signature.")
        tail_offset = max(0, size - 2048)
        fh.seek(tail_offset)
        tail = fh.read(2048)
        if b"%%EOF" not in tail:
            raise UploadValidationError("Incomplete or truncated PDF (missing %%EOF trailer).")
        if b"obj" not in head and size < 8192 and b"obj" not in tail:
            # Scan bounded prefix for PDF object structure.
            fh.seek(0)
            sample = fh.read(min(size, 65536))
            if b"obj" not in sample or b"endobj" not in sample:
                raise UploadValidationError("Malformed PDF structure.")


def _validate_svg_file(file_path: Path, config: RefdeckConfig) -> None:
    """Validate UTF-8 SVG structure and reject DTDs, scripts, event handlers, and unsafe URIs."""
    size = file_path.stat().st_size
    if size == 0:
        raise UploadValidationError("Uploaded SVG file is empty.")
    max_svg = min(config.effective_max_file_size_bytes, config.max_svg_size_bytes)
    if size > max_svg:
        raise UploadTooLargeError(
            f"SVG file exceeds maximum allowed size of {max_svg / (1024 * 1024):g} MB."
        )

    raw = file_path.read_bytes()
    if b"\x00" in raw:
        raise UploadValidationError("SVG contains invalid binary null bytes.")
    if _SVG_DANGEROUS_PREPARSE_RE.search(raw) is not None:
        raise UploadValidationError("SVG DTD/entity declarations are not allowed.")

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise UploadValidationError("SVG must be valid UTF-8 text.") from exc

    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise UploadValidationError("Malformed SVG XML document.") from exc

    root_tag = root.tag.rsplit("}", 1)[-1].lower()
    if root_tag != "svg":
        raise UnsupportedMediaError("XML file is not an SVG document.")

    node_count = 0
    for elem in root.iter():
        node_count += 1
        if node_count > _MAX_SVG_NODES:
            raise UploadValidationError("SVG exceeds element complexity limit.")
        tag = elem.tag.rsplit("}", 1)[-1].lower()
        if tag in _DISALLOWED_SVG_TAGS:
            raise UploadValidationError(f"Disallowed active element '<{tag}>' inside SVG.")
        if tag == "style" and elem.text:
            if _SVG_UNSAFE_URI_RE.search(elem.text) or _SVG_EXTERNAL_CSS_RE.search(elem.text):
                raise UploadValidationError("Unsafe CSS rule inside SVG <style> element.")

        for attr_key, attr_val in elem.attrib.items():
            attr_name = attr_key.rsplit("}", 1)[-1].lower()
            if attr_name.startswith("on"):
                raise UploadValidationError("Event handler attributes inside SVG are not allowed.")
            val_str = str(attr_val)
            if _SVG_UNSAFE_URI_RE.search(val_str):
                raise UploadValidationError("Unsafe script or data URI inside SVG attribute.")
            if attr_name == "style" and _SVG_EXTERNAL_CSS_RE.search(val_str):
                raise UploadValidationError("External URL references inside SVG style are not allowed.")


def _validate_text_file(file_path: Path) -> None:
    """Validate strictly UTF-8 plain text / Markdown without NUL or binary control bytes."""
    total = 0
    with open(file_path, "rb") as fh:
        # Read via bounded incremental UTF-8 check in 64 KB blocks.
        import codecs

        decoder = codecs.getincrementaldecoder("utf-8")("strict")
        while True:
            chunk = fh.read(UPLOAD_READ_CHUNK_SIZE)
            if not chunk:
                try:
                    decoder.decode(b"", final=True)
                except UnicodeDecodeError as exc:
                    raise UnsupportedMediaError("File is not valid UTF-8 text.") from exc
                break
            if b"\x00" in chunk:
                raise UnsupportedMediaError("Binary file rejected as text/markdown.")
            try:
                text = decoder.decode(chunk, final=False)
            except UnicodeDecodeError as exc:
                raise UnsupportedMediaError("File is not valid UTF-8 text.") from exc
            for ch in text:
                code = ord(ch)
                if code < 32 and ch not in ("\n", "\r", "\t"):
                    raise UnsupportedMediaError("Text file contains disallowed binary control bytes.")
            total += len(chunk)
    if total == 0:
        raise UploadValidationError("Uploaded text file is empty.")


def _looks_like_svg_bytes(header: bytes) -> bool:
    stripped = header.lstrip()
    if stripped.startswith(b"\xef\xbb\xbf"):
        stripped = stripped[3:].lstrip()
    low = stripped.lower()
    if low.startswith(b"<svg"):
        return True
    if low.startswith(b"<?xml") and b"<svg" in low:
        return True
    return False


def _sniff_format(header: bytes, *, client_filename: str | None = None) -> str:
    """Identify supported format strictly from magic/structure and block unsafe files."""
    ext = _client_ext(client_filename)
    for offset, sig, archive_kind in _ARCHIVE_SIGNATURES:
        end = offset + len(sig)
        if len(header) >= end and header[offset:end] == sig:
            if archive_kind == "ZIP" and ext == ".zip":
                return "ZIP"
            raise UnsupportedMediaError(
                f"Archive files ({archive_kind}) are not permitted without explicit .zip archive upload."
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
    if _PDF_MAGIC_RE.match(header) is not None:
        return "PDF"
    if _looks_like_svg_bytes(header):
        return "SVG"

    if ext in (".txt", ".md"):
        return "MD" if ext == ".md" else "TXT"

    raise UnsupportedMediaError(
        "Unsupported file format. Supported: PNG, JPG, WEBP, GIF, BMP, SVG, PDF, TXT, MD, and ZIP."
    )


def _optional_pillow_verify(
    file_path: Path, expected_format: str, config: RefdeckConfig
) -> None:
    """Run Pillow verification as an extra defense-in-depth check when installed."""
    if _PILImage is None or _PILImageFile is None:
        return

    allowed_list = sorted(
        fmt for fmt in config.allowed_formats if fmt in ("PNG", "JPEG", "WEBP", "GIF", "BMP")
    )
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


def validate_image_file(
    file_path: Path,
    config: RefdeckConfig,
    *,
    client_filename: str | None = None,
) -> str:
    """Validate file signature, content structure, dimensions, and security invariants."""
    config = config.pinned()
    try:
        with open(file_path, "rb") as fh:
            header = fh.read(512)
    except OSError as exc:
        raise UploadValidationError("Unable to inspect uploaded file.") from exc

    if not header:
        raise UploadValidationError("Uploaded file is empty.")

    detected_format = _sniff_format(header, client_filename=client_filename)
    if detected_format == "ZIP":
        return "ZIP"
    if detected_format not in config.allowed_formats:
        raise UnsupportedMediaError("Unsupported file format.")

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
    elif detected_format == "SVG":
        _validate_svg_file(file_path, config)
    elif detected_format == "PDF":
        _validate_pdf_file(file_path)
    elif detected_format in ("TXT", "MD"):
        _validate_text_file(file_path)

    if detected_format in ("PNG", "JPEG", "WEBP", "GIF", "BMP"):
        _optional_pillow_verify(file_path, detected_format, config)
    return detected_format


def _safe_zip_leaf_name(raw_entry_name: str) -> str:
    if not raw_entry_name or "\x00" in raw_entry_name:
        raise UploadValidationError("ZIP archive contains an invalid entry filename.")
    norm = raw_entry_name.replace("\\", "/")
    if norm.startswith("/") or ":" in norm.split("/", 1)[0]:
        raise UploadValidationError("ZIP archive contains unsafe absolute path.")
    parts = [p for p in PurePosixPath(norm).parts if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise UploadValidationError("ZIP archive contains unsafe traversal path.")
    return parts[-1]


def _storage_error_status(exc: BaseException) -> int:
    """Map a storage/IO failure to the HTTP status used in per-file upload errors."""
    if isinstance(exc, StorageFullError):
        return 507
    if isinstance(exc, StorageUnavailableError):
        return 503
    return 500


def _storage_error_message(exc: BaseException) -> str:
    """Return a concise, non-leaky message for a storage/IO failure."""
    if isinstance(exc, StorageFullError):
        return "Insufficient disk space to save file."
    if isinstance(exc, StorageUnavailableError):
        return "Storage directory is currently unavailable."
    if isinstance(exc, StorageError):
        return str(exc) or "Unable to save file."
    return "Unable to read or save uploaded file."


def _extract_and_validate_zip(
    zip_path: Path,
    storage: StorageManager,
    config: RefdeckConfig,
    *,
    zip_label: str,
    group: str,
    rename_enabled: bool,
    detect_duplicates: bool,
) -> tuple[list[ReferenceFile], list[UploadItemError], list[DuplicateReferenceInfo]]:
    """Safely validate and extract supported references from a ZIP collection."""
    config = config.pinned()
    uploaded: list[ReferenceFile] = []
    errors: list[UploadItemError] = []
    duplicates: list[DuplicateReferenceInfo] = []

    try:
        zf_ctx = zipfile.ZipFile(zip_path, "r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise UploadValidationError("Malformed or unreadable ZIP archive.") from exc

    staged: list[tuple[Path, str, str, str | None, str]] = []
    try:
        with zf_ctx as zf:
            infos = zf.infolist()
            valid_entries: list[tuple[zipfile.ZipInfo, str]] = []
            declared_total = 0
            max_single = config.effective_max_file_size_bytes

            for info in infos:
                if info.is_dir():
                    continue
                norm = info.filename.replace("\\", "/")
                if norm.startswith("__MACOSX/") or Path(norm).name in (".DS_Store", "Thumbs.db"):
                    continue
                if Path(norm).name.startswith("._"):
                    continue
                if info.flag_bits & 0x1:
                    raise UploadValidationError("Encrypted ZIP archives are not supported.")
                unix_mode = (info.external_attr >> 16) & 0o170000
                if unix_mode == 0o120000:
                    raise UploadValidationError("ZIP archive symbolic links are not permitted.")

                leaf = _safe_zip_leaf_name(info.filename)
                if len(valid_entries) >= config.max_zip_entries:
                    raise UploadValidationError(
                        f"ZIP archive exceeds maximum of {config.max_zip_entries} files."
                    )
                if info.file_size < 0 or info.file_size > max_single:
                    raise UploadTooLargeError(
                        f"ZIP entry '{leaf}' exceeds maximum single file size limit."
                    )
                if info.compress_size == 0 and info.file_size > 1024:
                    raise UploadValidationError("Suspicious compressed ZIP header detected.")
                declared_total += info.file_size
                if declared_total > config.max_zip_uncompressed_bytes:
                    raise UploadTooLargeError("ZIP archive total uncompressed size exceeds limit.")
                valid_entries.append((info, leaf))

            if not valid_entries:
                raise UploadValidationError("ZIP archive contains no reference files.")

            cumulative_actual = 0
            for info, leaf in valid_entries:
                temp_member, fd = storage.create_temp_file()
                actual_bytes = 0
                try:
                    with zf.open(info, "r") as src, os.fdopen(fd, "wb") as dst:
                        while True:
                            chunk = src.read(UPLOAD_READ_CHUNK_SIZE)
                            if not chunk:
                                break
                            actual_bytes += len(chunk)
                            cumulative_actual += len(chunk)
                            if actual_bytes > max_single or actual_bytes > info.file_size:
                                raise UploadValidationError(
                                    f"ZIP entry '{leaf}' exceeds declared or allowed size (possible ZIP bomb)."
                                )
                            if cumulative_actual > config.max_zip_uncompressed_bytes:
                                raise UploadTooLargeError(
                                    "ZIP archive exceeds uncompressed extraction limit."
                                )
                            dst.write(chunk)
                        dst.flush()

                    if actual_bytes == 0:
                        storage.discard_temp_file(temp_member)
                        errors.append(
                            UploadItemError(f"{zip_label}/{leaf}", "ZIP entry is empty.", 400)
                        )
                        continue

                    fmt = validate_image_file(temp_member, config, client_filename=leaf)
                    if fmt == "ZIP":
                        raise UnsupportedMediaError("Nested ZIP archives are not permitted.")
                    ext = FORMAT_TO_EXTENSION[fmt]
                    stem = resolve_target_stem(leaf, rename_enabled=rename_enabled)
                    staged.append((temp_member, fmt, ext, stem, leaf))
                    temp_member = None  # ownership moved to staged
                except UploadError as exc:
                    if temp_member is not None:
                        storage.discard_temp_file(temp_member)
                    errors.append(UploadItemError(f"{zip_label}/{leaf}", str(exc), exc.status_code))
                except (zipfile.BadZipFile, RuntimeError, EOFError, zlib.error, ValueError):
                    if temp_member is not None:
                        storage.discard_temp_file(temp_member)
                    errors.append(
                        UploadItemError(
                            f"{zip_label}/{leaf}",
                            "Malformed or corrupted ZIP entry stream.",
                            400,
                        )
                    )
                except BaseException:
                    if temp_member is not None:
                        storage.discard_temp_file(temp_member)
                    raise

        for temp_member, fmt, ext, stem, leaf in staged:
            try:
                if detect_duplicates:
                    digest = compute_file_sha256(temp_member)
                    dup = storage.find_duplicate_by_sha256(
                        digest, size_bytes=temp_member.stat().st_size
                    )
                    if dup is not None:
                        storage.discard_temp_file(temp_member)
                        duplicates.append(
                            DuplicateReferenceInfo(
                                original_name=f"{stem or 'item'}{ext}",
                                existing=dup,
                            )
                        )
                        continue
                ref = storage.commit_temp_file(
                    temp_member,
                    ext,
                    preferred_stem=stem,
                    group=group,
                    fmt=fmt,
                )
                uploaded.append(ref)
            except (StorageError, OSError) as exc:
                # Keep members already committed; report this one individually.
                errors.append(
                    UploadItemError(
                        f"{zip_label}/{leaf}",
                        _storage_error_message(exc),
                        _storage_error_status(exc),
                    )
                )
            finally:
                storage.discard_temp_file(temp_member)
    except BaseException:
        for temp_member, _fmt, _ext, _stem, _leaf in staged:
            storage.discard_temp_file(temp_member)
        raise

    return uploaded, errors, duplicates


class UploadProcessor:
    """Coordinates bounded, validated, concurrent-safe file uploads."""

    def __init__(self, storage: StorageManager, config: RefdeckConfig) -> None:
        self.storage = storage
        self.config = config
        self._semaphore = threading.Semaphore(config.max_concurrent_uploads)

    def process_parsed_parts(
        self,
        parts: list[ParsedUploadPart],
        *,
        group: str = "",
        detect_duplicates: bool | None = None,
        config: RefdeckConfig | None = None,
    ) -> UploadBatchResult:
        """Validate streamed temporary upload parts and commit valid files to storage."""
        cfg = (config or self.config).pinned()
        max_files = cfg.effective_max_files_per_request
        if not parts:
            raise UploadValidationError("No files provided.")
        if len(parts) > max_files:
            raise UploadValidationError(
                f"Too many files in one request (maximum {max_files})."
            )

        clean_group = validate_group_name(group)
        settings = load_user_settings()
        rename_enabled = (
            cfg.rename_enabled
            if cfg.rename_enabled is not None
            else bool(settings.get("rename_enabled", get_rename_enabled()))
        )
        check_dupes = (
            detect_duplicates
            if detect_duplicates is not None
            else (
                cfg.detect_duplicates
                if cfg.detect_duplicates is not None
                else bool(settings.get("detect_duplicates", False))
            )
        )

        uploaded: list[ReferenceFile] = []
        errors: list[UploadItemError] = []
        duplicates: list[DuplicateReferenceInfo] = []

        try:
            self._process_parts_locked(
                parts,
                cfg=cfg,
                clean_group=clean_group,
                rename_enabled=rename_enabled,
                check_dupes=check_dupes,
                uploaded=uploaded,
                errors=errors,
                duplicates=duplicates,
            )
        finally:
            # Guarantee no temp file outlives the request, even for parts that
            # were never reached because of an unexpected error.
            for part in parts:
                if part.temp_path is not None:
                    self.storage.discard_temp_file(part.temp_path)

        return UploadBatchResult(uploaded=uploaded, errors=errors, duplicates=duplicates)

    def _process_parts_locked(
        self,
        parts: list[ParsedUploadPart],
        *,
        cfg: RefdeckConfig,
        clean_group: str,
        rename_enabled: bool,
        check_dupes: bool,
        uploaded: list[ReferenceFile],
        errors: list[UploadItemError],
        duplicates: list[DuplicateReferenceInfo],
    ) -> None:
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

                    fmt = validate_image_file(
                        temp_path, cfg, client_filename=part.filename
                    )
                    if fmt == "ZIP":
                        zip_up, zip_err, zip_dups = _extract_and_validate_zip(
                            temp_path,
                            self.storage,
                            cfg,
                            zip_label=label,
                            group=clean_group,
                            rename_enabled=rename_enabled,
                            detect_duplicates=check_dupes,
                        )
                        uploaded.extend(zip_up)
                        errors.extend(zip_err)
                        duplicates.extend(zip_dups)
                        continue

                    if check_dupes:
                        digest = compute_file_sha256(temp_path)
                        dup = self.storage.find_duplicate_by_sha256(
                            digest, size_bytes=temp_path.stat().st_size
                        )
                        if dup is not None:
                            duplicates.append(
                                DuplicateReferenceInfo(original_name=label, existing=dup)
                            )
                            continue

                    extension = FORMAT_TO_EXTENSION[fmt]
                    preferred_stem = resolve_target_stem(
                        part.filename,
                        rename_enabled=rename_enabled,
                    )
                    ref = self.storage.commit_temp_file(
                        temp_path,
                        extension,
                        preferred_stem=preferred_stem,
                        group=clean_group,
                        fmt=fmt,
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
                            error="Insufficient disk space to save file.",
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
                except (StorageError, OSError) as exc:
                    errors.append(
                        UploadItemError(
                            original_name=label,
                            error=_storage_error_message(exc),
                            status_code=_storage_error_status(exc),
                        )
                    )
                except (ValueError, struct.error, zipfile.LargeZipFile):
                    errors.append(
                        UploadItemError(
                            original_name=label,
                            error="Malformed or corrupted file.",
                            status_code=400,
                        )
                    )
                finally:
                    if temp_path is not None:
                        self.storage.discard_temp_file(temp_path)
