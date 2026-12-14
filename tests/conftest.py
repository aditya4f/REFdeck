"""Shared pure-Python test helpers, image generators, and live HTTP client."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import http.client
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import threading
from typing import Any
import zlib

import pytest

from refdeck.config import RefdeckConfig
from refdeck.server import RefdeckHTTPServer, create_server
from refdeck.storage import StorageManager

_SAMPLE_JPEG_24X18 = (
    b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    b"\xff\xdb\x00C\x00\x08\x06\x06\x07\x06\x05\x08\x07\x07\x07\t\t\x08\n\x0c"
    b"\x14\r\x0c\x0b\x0b\x0c\x19\x12\x13\x0f\x14\x1d\x1a\x1f\x1e\x1d\x1a\x1c"
    b"\x1c $.' \",#\x1c\x1c(7),01444\x1f'9=82<.342\xff\xdb\x00C\x01\t\t\t\x0c"
    b"\x0b\x0c\x18\r\r\x182!\x1c!222222222222222222222222222222222222222222"
    b"22222222\xff\xc0\x00\x11\x08\x00\x12\x00\x18\x03\x01\"\x00\x02\x11\x01"
    b"\x03\x11\x01\xff\xc4\x00\x1f\x00\x00\x01\x05\x01\x01\x01\x01\x01\x01\x00"
    b"\x00\x00\x00\x00\x00\x00\x00\x01\x02\x03\x04\x05\x06\x07\x08\t\n\x0b\xff"
    b"\xc4\x00\xb5\x10\x00\x02\x01\x03\x03\x02\x04\x03\x05\x05\x04\x04\x00\x00"
    b"\x01}\x01\x02\x03\x00\x04\x11\x05\x12!1A\x06\x13Qa\x07\"q\x142\x81\x91"
    b"\xa1\x08#B\xb1\xc1\x15R\xd1\xf0$3br\x82\t\n\x16\x17\x18\x19\x1a%&'()*456"
    b"789:CDEFGHIJSTUVWXYZcdefghijstuvwxyz\x83\x84\x85\x86\x87\x88\x89\x8a\x92"
    b"\x93\x94\x95\x96\x97\x98\x99\x9a\xa2\xa3\xa4\xa5\xa6\xa7\xa8\xa9\xaa\xb2"
    b"\xb3\xb4\xb5\xb6\xb7\xb8\xb9\xba\xc2\xc3\xc4\xc5\xc6\xc7\xc8\xc9\xca\xd2"
    b"\xd3\xd4\xd5\xd6\xd7\xd8\xd9\xda\xe1\xe2\xe3\xe4\xe5\xe6\xe7\xe8\xe9\xea"
    b"\xf1\xf2\xf3\xf4\xf5\xf6\xf7\xf8\xf9\xfa\xff\xc4\x00\x1f\x01\x00\x03\x01"
    b"\x01\x01\x01\x01\x01\x01\x01\x01\x00\x00\x00\x00\x00\x00\x01\x02\x03\x04"
    b"\x05\x06\x07\x08\t\n\x0b\xff\xc4\x00\xb5\x11\x00\x02\x01\x02\x04\x04\x03"
    b"\x04\x07\x05\x04\x04\x00\x01\x02w\x00\x01\x02\x03\x11\x04\x05!1\x06\x12"
    b"AQ\x07aq\x13\"2\x81\x08\x14B\xb1\xa1\x91\xc1\t#3R\xf0\x15br\xd1\n\x16$4"
    b"\xe1%\xf1\x17\x18\x19\x1a&'()*56789:CDEFGHIJSTUVWXYZcdefghijstuvwxyz\x82"
    b"\x83\x84\x85\x86\x87\x88\x89\x8a\x92\x93\x94\x95\x96\x97\x98\x99\x9a\xa2"
    b"\xa3\xa4\xa5\xa6\xa7\xa8\xa9\xaa\xb2\xb3\xb4\xb5\xb6\xb7\xb8\xb9\xba\xc2"
    b"\xc3\xc4\xc5\xc6\xc7\xc8\xc9\xca\xd2\xd3\xd4\xd5\xd6\xd7\xd8\xd9\xda\xe2"
    b"\xe3\xe4\xe5\xe6\xe7\xe8\xe9\xea\xf2\xf3\xf4\xf5\xf6\xf7\xf8\xf9\xfa\xff"
    b"\xda\x00\x0c\x03\x01\x00\x02\x11\x03\x11\x00?\x00\xc8\xa2\x8a+\xeb\xcf"
    b"\x95\n(\xa2\x80\n(\xa2\x80\n(\xa2\x80?\xff\xd9"
)

_SAMPLE_WEBP_24X18 = (
    b"RIFFH\x00\x00\x00WEBPVP8 <\x00\x00\x00p\x03\x00\x9d\x01*\x18\x00\x12\x00"
    b">m4\x95G\xa4#\"!(\x08\x00\x80\r\x89e\x00\xccJ\x80~\x00\x00A\x94\x10\x00"
    b"\xfe\xe9\xec\xff\xff3D\xc71\xfc\x99\xff\xf9J\xbc\x167iA\xe5X\x00\x00"
)


# Minimal stand-in for a running REFdeck server in a *separate* process: it owns
# a loopback listener and keeps accepting connections, exactly like the real
# server's accept loop. Never-accepting listeners must not be used for liveness
# probes: unaccepted probe connections fill the kernel accept queue, whose size
# differs by OS (Linux fits backlog+1, macOS/XNU only backlog), so later probes
# would be refused on some platforms.
_FAKE_SERVER_SCRIPT = """
import socket, sys
srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
srv.bind(("127.0.0.1", 0))
srv.listen(16)
sys.stdout.write(str(srv.getsockname()[1]) + "\\n")
sys.stdout.flush()
while True:
    conn, _ = srv.accept()
    conn.close()
"""


@contextmanager
def running_server_process() -> Iterator[tuple[int, int]]:
    """Run a live loopback server in a child process; yield (pid, port).

    On exit the process is terminated and reaped, so both its PID and port are dead.
    """
    proc = subprocess.Popen(
        [sys.executable, "-I", "-c", _FAKE_SERVER_SCRIPT],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    try:
        assert proc.stdout is not None
        line = proc.stdout.readline().strip()
        if not line.isdigit():
            raise RuntimeError(f"fake server failed to start (output: {line!r})")
        yield proc.pid, int(line)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
        if proc.stdout is not None:
            proc.stdout.close()


@pytest.fixture(autouse=True)
def _isolated_refdeck_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure tests never read or mutate the user's real REFdeck config directory."""
    monkeypatch.setenv("REFDECK_CONFIG_DIR", str(tmp_path / ".refdeck_test_config"))


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def _make_png(width: int, height: int, color: tuple[int, int, int], noisy: bool = False) -> bytes:
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    if noisy:
        raw_rows = b"".join(b"\x00" + os.urandom(width * 3) for _ in range(height))
    else:
        row = b"\x00" + bytes(color) * width
        raw_rows = row * height
    idat = zlib.compress(raw_rows)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")


def _make_bmp(width: int, height: int, color: tuple[int, int, int]) -> bytes:
    b, g, r = color[2], color[1], color[0]
    row_raw = bytes((b, g, r)) * width
    pad = (4 - (len(row_raw) % 4)) % 4
    row = row_raw + (b"\x00" * pad)
    pixel_data = row * height
    bf_off_bits = 14 + 40
    bf_size = bf_off_bits + len(pixel_data)
    file_hdr = struct.pack("<2sIHHI", b"BM", bf_size, 0, 0, bf_off_bits)
    dib_hdr = struct.pack("<IiiHHIIIIII", 40, width, height, 1, 24, 0, len(pixel_data), 2835, 2835, 0, 0)
    return file_hdr + dib_hdr + pixel_data


def _make_gif(width: int, height: int, color: tuple[int, int, int]) -> bytes:
    # Minimal valid 1-color LZW GIF89a (single color index 0 repeated width*height times).
    header = b"GIF89a"
    lsd = struct.pack("<HHBBB", width, height, 0x80, 0, 0)
    gct = bytes(color) + b"\x00\x00\x00"
    img_desc = struct.pack("<BHHHHB", 0x2C, 0, 0, width, height, 0)
    lzw_min = b"\x02"
    # LZW stream for up to ~2000 zero pixels: clear(4), run of 0s, EOI(5)
    # Encode dynamically using simple variable-width 3-bit LZW symbols (only clear=4, 0, eoi=5).
    pixels = width * height
    codes = [4] + [0] * pixels + [5]
    bit_buf = 0
    bit_len = 0
    out = bytearray()
    code_size = 3
    next_code = 6
    for idx, code in enumerate(codes):
        bit_buf |= code << bit_len
        bit_len += code_size
        while bit_len >= 8:
            out.append(bit_buf & 0xFF)
            bit_buf >>= 8
            bit_len -= 8
        if idx > 0 and code != 5:
            next_code += 1
            if next_code == (1 << code_size) and code_size < 12:
                code_size += 1
    if bit_len > 0:
        out.append(bit_buf & 0xFF)

    subblocks = bytearray()
    for i in range(0, len(out), 255):
        chunk = out[i : i + 255]
        subblocks.append(len(chunk))
        subblocks.extend(chunk)
    subblocks.append(0)
    return header + lsd + gct + img_desc + lzw_min + bytes(subblocks) + b";"


def make_image_bytes(
    fmt: str = "PNG",
    size: tuple[int, int] = (24, 18),
    color: tuple[int, int, int] = (40, 120, 200),
    noisy: bool = False,
) -> bytes:
    """Create valid binary image bytes in pure Python without external dependencies."""
    fmt_u = fmt.upper()
    if fmt_u == "PNG":
        return _make_png(size[0], size[1], color, noisy=noisy)
    if fmt_u == "BMP":
        return _make_bmp(size[0], size[1], color)
    if fmt_u == "GIF":
        return _make_gif(size[0], size[1], color)
    if fmt_u == "JPEG":
        return _SAMPLE_JPEG_24X18
    if fmt_u == "WEBP":
        return _SAMPLE_WEBP_24X18
    raise ValueError(f"Unsupported test image format: {fmt}")


def write_temp_image(storage: StorageManager, data: bytes) -> Path:
    """Write bytes into a StorageManager temporary file for storage unit tests."""
    temp_path, fd = storage.create_temp_file()
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    return temp_path


def encode_multipart(
    files: list[tuple[str, tuple[str, bytes, str]]],
    boundary: str = "----REFdeckTestBoundary7MA4YWxkTrZu0gW",
) -> tuple[bytes, str]:
    """Build a standard RFC 7578 multipart/form-data request payload."""
    parts: list[bytes] = []
    b_bytes = boundary.encode("ascii")
    for field_name, (filename, content, content_type) in files:
        parts.append(b"--" + b_bytes + b"\r\n")
        parts.append(
            f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'.encode(
                "utf-8"
            )
        )
        parts.append(f"Content-Type: {content_type}\r\n\r\n".encode("ascii"))
        parts.append(content)
        parts.append(b"\r\n")
    parts.append(b"--" + b_bytes + b"--\r\n")
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


@dataclass
class HTTPTestResponse:
    """Simple HTTP response wrapper matching TestClient conventions."""

    status_code: int
    headers: dict[str, str]
    content: bytes

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.content.decode("utf-8"))


class LiveHTTPClient:
    """Manages a real localhost RefdeckHTTPServer for integration and security tests."""

    def __init__(self, server: RefdeckHTTPServer) -> None:
        self.server = server
        self.host = server.config.host
        self.port = server.config.port
        self._thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self._thread.start()

    def request(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        files: list[tuple[str, tuple[str, bytes, str]]] | None = None,
        body: bytes | None = None,
        timeout: float = 5.0,
    ) -> HTTPTestResponse:
        req_headers = dict(headers or {})
        payload = body
        if files is not None:
            payload, content_type = encode_multipart(files)
            req_headers.setdefault("Content-Type", content_type)

        conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        try:
            skip_host = any(k.lower() == "host" for k in req_headers)
            conn.putrequest(method, path, skip_host=skip_host)
            if payload is not None and not any(
                k.lower() == "content-length" for k in req_headers
            ):
                req_headers["Content-Length"] = str(len(payload))
            for k, v in req_headers.items():
                conn.putheader(k, v)
            try:
                conn.endheaders(payload)
            except (BrokenPipeError, ConnectionResetError):
                # Server closed socket early after returning an error response (e.g. 413).
                pass
            resp = conn.getresponse()
            raw = resp.read()
            hdrs = {k.lower(): v for k, v in resp.getheaders()}
            return HTTPTestResponse(
                status_code=resp.status,
                headers=hdrs,
                content=raw,
            )
        finally:
            conn.close()

    def get(self, path: str, **kwargs: Any) -> HTTPTestResponse:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, **kwargs: Any) -> HTTPTestResponse:
        return self.request("POST", path, **kwargs)

    def delete(self, path: str, **kwargs: Any) -> HTTPTestResponse:
        return self.request("DELETE", path, **kwargs)

    def close(self) -> None:
        self.server.shutdown()
        self._thread.join(timeout=5.0)
        self.server.server_close()


def make_test_client(
    tmp_path: Path,
    token: str,
    on_upload=None,
    on_upload_error=None,
    on_rename=None,
    on_delete=None,
    **config_overrides: Any,
) -> tuple[LiveHTTPClient, RefdeckConfig, StorageManager]:
    """Create a real localhost RefdeckHTTPServer + LiveHTTPClient bound to port 0."""
    config = RefdeckConfig(
        project_dir=tmp_path,
        port=0,
        token=token,
        **config_overrides,
    )
    storage = StorageManager(tmp_path)
    server = create_server(
        config=config,
        storage=storage,
        on_upload=on_upload,
        on_upload_error=on_upload_error,
        on_rename=on_rename,
        on_delete=on_delete,
    )
    client = LiveHTTPClient(server)
    return client, server.config, storage
