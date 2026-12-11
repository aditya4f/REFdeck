"""Pure-Python streaming multipart/form-data parser with strict size and part caps."""

from __future__ import annotations

from dataclasses import dataclass
from email.message import Message
from email.parser import BytesParser
from email.utils import collapse_rfc2231_value
import errno
import os
from pathlib import Path
from typing import BinaryIO

from refdeck.config import UPLOAD_READ_CHUNK_SIZE
from refdeck.storage import StorageFullError, StorageManager, StorageUnavailableError

_MAX_PREAMBLE_BYTES = 8 * 1024
_MAX_PART_HEADER_BYTES = 16 * 1024
_MAX_NON_FILE_FIELD_BYTES = 64 * 1024


class MultipartError(Exception):
    """Base error raised during multipart request parsing."""

    status_code: int = 400


class MultipartTooLargeError(MultipartError):
    """Raised when total request payload exceeds configured limit."""

    status_code = 413


class MultipartValidationError(MultipartError):
    """Raised when multipart framing or part limits are invalid."""

    status_code = 400


@dataclass(frozen=True)
class ParsedUploadPart:
    """Represents a single streamed multipart file written to a temporary file."""

    field_name: str
    filename: str
    content_type: str | None
    temp_path: Path | None
    size_bytes: int
    oversized: bool = False
    error_message: str | None = None


def extract_multipart_boundary(content_type: str | None) -> bytes:
    """Extract and validate the multipart/form-data boundary parameter."""
    if not content_type:
        raise MultipartValidationError("Missing Content-Type header.")

    msg = Message()
    msg["content-type"] = content_type
    if msg.get_content_type() != "multipart/form-data":
        raise MultipartValidationError("Expected multipart/form-data request.")

    boundary = msg.get_param("boundary")
    if isinstance(boundary, tuple):
        boundary = collapse_rfc2231_value(boundary)
    if not isinstance(boundary, str) or not boundary:
        raise MultipartValidationError("Missing multipart boundary.")

    if len(boundary) > 200 or any(ch in boundary for ch in ("\r", "\n", "\x00")):
        raise MultipartValidationError("Invalid multipart boundary.")

    try:
        return boundary.encode("ascii")
    except UnicodeEncodeError as exc:
        raise MultipartValidationError("Invalid multipart boundary encoding.") from exc


def _parse_part_headers(header_bytes: bytes) -> tuple[str, str | None, str | None]:
    """Extract field name, optional filename, and optional Content-Type from part headers."""
    msg = BytesParser().parsebytes(header_bytes)
    disp = msg.get("Content-Disposition")
    if not disp:
        raise MultipartValidationError("Missing Content-Disposition header in multipart part.")

    disp_type = msg.get_content_disposition()
    if disp_type != "form-data":
        raise MultipartValidationError("Unsupported Content-Disposition in multipart part.")

    name = msg.get_param("name", header="content-disposition")
    if isinstance(name, tuple):
        name = collapse_rfc2231_value(name)
    field_name = str(name) if name is not None else ""

    raw_filename = msg.get_param("filename", header="content-disposition")
    filename: str | None = None
    if raw_filename is not None:
        if isinstance(raw_filename, tuple):
            filename = collapse_rfc2231_value(raw_filename)
        else:
            filename = str(raw_filename)

    part_ct = msg.get("Content-Type")
    part_content_type = msg.get_content_type() if part_ct else None
    return field_name, filename, part_content_type


class _BoundedBodyReader:
    """Read HTTP request body bytes (Content-Length or chunked) up to max_request_bytes."""

    def __init__(
        self,
        stream: BinaryIO,
        content_length: int | None,
        chunked: bool,
        max_request_bytes: int,
    ) -> None:
        self.stream = stream
        self.content_length = content_length
        self.chunked = chunked
        self.max_request_bytes = max_request_bytes
        self.total_read = 0
        self._remaining = content_length if content_length is not None else 0
        self._chunk_remaining = 0
        self._chunked_eof = False

    def read_some(self, hint: int = UPLOAD_READ_CHUNK_SIZE) -> bytes:
        """Read next chunk of request body or return b'' on EOF."""
        if self.chunked:
            data = self._read_chunked(hint)
        else:
            if self._remaining <= 0:
                return b""
            to_read = min(hint, self._remaining)
            data = self.stream.read(to_read)
            if not data:
                raise MultipartValidationError("Upload stream ended unexpectedly.")
            self._remaining -= len(data)

        self.total_read += len(data)
        if self.total_read > self.max_request_bytes:
            raise MultipartTooLargeError("Upload payload exceeds request size limit.")
        return data

    def _read_chunked(self, hint: int) -> bytes:
        if self._chunked_eof:
            return b""
        while self._chunk_remaining == 0:
            size_line = self.stream.readline(1024)
            if not size_line:
                raise MultipartValidationError("Truncated chunked upload stream.")
            if len(size_line) > 512 or not size_line.endswith(b"\n"):
                raise MultipartValidationError("Malformed chunk header.")
            size_hex = size_line.split(b";", 1)[0].strip()
            try:
                chunk_size = int(size_hex, 16)
            except ValueError as exc:
                raise MultipartValidationError("Invalid chunk size.") from exc
            if chunk_size < 0:
                raise MultipartValidationError("Invalid chunk size.")
            if chunk_size == 0:
                # Drain trailing empty line / trailers cleanly.
                while True:
                    trailer = self.stream.readline(1024)
                    if not trailer or trailer in (b"\r\n", b"\n"):
                        break
                self._chunked_eof = True
                return b""
            self._chunk_remaining = chunk_size

        data = self.stream.read(min(hint, self._chunk_remaining))
        if not data:
            raise MultipartValidationError("Truncated chunked payload.")
        self._chunk_remaining -= len(data)
        if self._chunk_remaining == 0:
            crlf = self.stream.read(2)
            if crlf != b"\r\n":
                raise MultipartValidationError("Malformed chunk terminator.")
        return data


def parse_multipart_stream(
    stream: BinaryIO,
    content_type: str | None,
    content_length: int | None,
    chunked: bool,
    storage: StorageManager,
    max_file_size_bytes: int,
    max_files_per_request: int,
    max_request_bytes: int,
) -> list[ParsedUploadPart]:
    """Stream multipart/form-data file parts directly into `refds/` temp files."""
    if not chunked and content_length is None:
        raise MultipartValidationError("Missing Content-Length header.")
    if content_length is not None:
        if content_length < 0:
            raise MultipartValidationError("Invalid Content-Length header.")
        if content_length > max_request_bytes:
            raise MultipartTooLargeError("Upload payload exceeds request size limit.")

    boundary = extract_multipart_boundary(content_type)
    first_marker = b"--" + boundary
    part_delim = b"\r\n--" + boundary
    keep_tail = len(part_delim) - 1

    reader = _BoundedBodyReader(
        stream=stream,
        content_length=content_length,
        chunked=chunked,
        max_request_bytes=max_request_bytes,
    )

    buf = b""

    def fill_at_least(min_bytes: int, max_limit: int | None = None) -> bool:
        nonlocal buf
        while len(buf) < min_bytes:
            chunk = reader.read_some()
            if not chunk:
                return False
            buf += chunk
            if max_limit is not None and len(buf) > max_limit:
                return True
        return True

    # Find initial boundary.
    while True:
        idx = buf.find(first_marker)
        if idx != -1:
            break
        if len(buf) > _MAX_PREAMBLE_BYTES:
            raise MultipartValidationError("Invalid multipart preamble.")
        chunk = reader.read_some()
        if not chunk:
            raise MultipartValidationError("Missing initial multipart boundary.")
        buf += chunk

    buf = buf[idx + len(first_marker) :]
    if not fill_at_least(2):
        raise MultipartValidationError("Truncated multipart boundary.")
    if buf[:2] == b"--":
        return []
    if buf[:2] != b"\r\n":
        raise MultipartValidationError("Malformed multipart boundary.")
    buf = buf[2:]

    parts: list[ParsedUploadPart] = []
    part_count = 0
    file_count = 0
    max_parts = max_files_per_request + 10

    try:
        while True:
            part_count += 1
            if part_count > max_parts:
                raise MultipartValidationError(
                    f"Too many multipart sections (maximum {max_files_per_request} files)."
                )

            # Read part headers up to \r\n\r\n.
            while True:
                hdr_end = buf.find(b"\r\n\r\n")
                if hdr_end != -1:
                    break
                if len(buf) > _MAX_PART_HEADER_BYTES:
                    raise MultipartValidationError("Multipart part headers exceed limit.")
                chunk = reader.read_some()
                if not chunk:
                    raise MultipartValidationError("Truncated multipart part headers.")
                buf += chunk

            header_bytes = buf[:hdr_end]
            buf = buf[hdr_end + 4 :]

            field_name, filename, part_content_type = _parse_part_headers(header_bytes)

            if filename is None:
                # Non-file form field: discard safely within bound.
                field_bytes = 0
                while True:
                    d_idx = buf.find(part_delim)
                    if d_idx != -1:
                        field_bytes += d_idx
                        if field_bytes > _MAX_NON_FILE_FIELD_BYTES:
                            raise MultipartValidationError("Form field exceeds size limit.")
                        buf = buf[d_idx + len(part_delim) :]
                        break
                    safe_len = max(0, len(buf) - keep_tail)
                    field_bytes += safe_len
                    if field_bytes > _MAX_NON_FILE_FIELD_BYTES:
                        raise MultipartValidationError("Form field exceeds size limit.")
                    buf = buf[safe_len:]
                    chunk = reader.read_some()
                    if not chunk:
                        raise MultipartValidationError("Truncated multipart body.")
                    buf += chunk
            else:
                file_count += 1
                if file_count > max_files_per_request:
                    raise MultipartValidationError(
                        f"Too many files in one request (maximum {max_files_per_request})."
                    )

                temp_path, fd = storage.create_temp_file()
                try:
                    out_f = os.fdopen(fd, "wb")
                except BaseException:
                    os.close(fd)
                    storage.discard_temp_file(temp_path)
                    raise

                part_bytes = 0
                oversized = False
                error_message: str | None = None

                try:
                    with out_f:
                        while True:
                            d_idx = buf.find(part_delim)
                            if d_idx != -1:
                                piece = buf[:d_idx]
                                buf = buf[d_idx + len(part_delim) :]
                                part_bytes += len(piece)
                                if not oversized and part_bytes > max_file_size_bytes:
                                    oversized = True
                                    max_mb = max_file_size_bytes / (1024 * 1024)
                                    error_message = (
                                        f"File exceeds maximum allowed size of {max_mb:g} MB."
                                    )
                                if not oversized and piece:
                                    try:
                                        out_f.write(piece)
                                    except OSError as exc:
                                        if exc.errno == errno.ENOSPC:
                                            raise StorageFullError(
                                                "Insufficient disk space during upload."
                                            ) from exc
                                        raise StorageUnavailableError(
                                            "Storage directory is not writable."
                                        ) from exc
                                break

                            safe_len = max(0, len(buf) - keep_tail)
                            if safe_len > 0:
                                piece = buf[:safe_len]
                                buf = buf[safe_len:]
                                part_bytes += len(piece)
                                if not oversized and part_bytes > max_file_size_bytes:
                                    oversized = True
                                    max_mb = max_file_size_bytes / (1024 * 1024)
                                    error_message = (
                                        f"File exceeds maximum allowed size of {max_mb:g} MB."
                                    )
                                if not oversized:
                                    try:
                                        out_f.write(piece)
                                    except OSError as exc:
                                        if exc.errno == errno.ENOSPC:
                                            raise StorageFullError(
                                                "Insufficient disk space during upload."
                                            ) from exc
                                        raise StorageUnavailableError(
                                            "Storage directory is not writable."
                                        ) from exc

                            chunk = reader.read_some()
                            if not chunk:
                                raise MultipartValidationError("Upload stream interrupted.")
                            buf += chunk

                        if not oversized:
                            try:
                                out_f.flush()
                            except OSError as exc:
                                if exc.errno == errno.ENOSPC:
                                    raise StorageFullError(
                                        "Insufficient disk space during upload."
                                    ) from exc
                                raise StorageUnavailableError(
                                    "Storage directory is not writable."
                                ) from exc
                except BaseException:
                    storage.discard_temp_file(temp_path)
                    raise

                if oversized:
                    storage.discard_temp_file(temp_path)
                    parts.append(
                        ParsedUploadPart(
                            field_name=field_name,
                            filename=filename,
                            content_type=part_content_type,
                            temp_path=None,
                            size_bytes=part_bytes,
                            oversized=True,
                            error_message=error_message,
                        )
                    )
                else:
                    parts.append(
                        ParsedUploadPart(
                            field_name=field_name,
                            filename=filename,
                            content_type=part_content_type,
                            temp_path=temp_path,
                            size_bytes=part_bytes,
                        )
                    )

            # Determine if this was the closing boundary or if another part follows.
            if not fill_at_least(2):
                raise MultipartValidationError("Truncated multipart closing boundary.")
            if buf[:2] == b"--":
                break
            if buf[:2] != b"\r\n":
                raise MultipartValidationError("Malformed multipart boundary suffix.")
            buf = buf[2:]

        return parts
    except BaseException:
        for part in parts:
            if part.temp_path is not None:
                storage.discard_temp_file(part.temp_path)
        raise
