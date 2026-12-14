"""Security tests for archive bombs, image decompression bombs, limits, and portability."""

from __future__ import annotations

import os
from pathlib import Path
import platform
import shutil
import socket
import struct
import threading
import time
import zlib

import pytest

from refdeck.cli import bind_local_socket
from refdeck.clipboard import copy_text
from refdeck.naming import resolve_target_stem
from refdeck.security import generate_session_token
from refdeck.server import create_server
from refdeck.storage import StorageManager
from refdeck.uploader import UploadValidationError, validate_image_file
from tests.conftest import make_image_bytes, make_test_client


def _make_tar_bytes() -> bytes:
    buf = bytearray(512)
    buf[0:8] = b"evil.txt"
    buf[257:262] = b"ustar"
    return bytes(buf) + b"\x00" * 1024


@pytest.mark.parametrize(
    ("archive_name", "payload"),
    [
        ("fake.png", b"PK\x03\x04\x14\x00\x00\x00" + b"A" * 64),
        ("spoofed_zip.jpg", b"PK\x03\x04\x14\x00\x00\x00" + b"A" * 64),
        ("archive.rar", b"Rar!\x1a\x07\x01\x00" + b"A" * 64),
        ("bomb.7z", b"7z\xbc\xaf\x27\x1c\x00\x04" + b"A" * 64),
        ("bomb.gz", b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x02\xff" + b"A" * 32),
        ("bomb.bz2", b"BZh91AY&SY" + b"A" * 32),
        ("bomb.xz", b"\xfd7zXZ\x00" + b"A" * 32),
        ("disguised_tar.png", _make_tar_bytes()),
    ],
)
def test_archive_uploads_explicitly_rejected(
    tmp_path: Path, archive_name: str, payload: bytes
) -> None:
    token = generate_session_token()
    client, _, storage = make_test_client(tmp_path, token=token)
    try:
        resp = client.post(
            "/api/upload",
            headers={"X-REFdeck-Token": token},
            files=[("files", (archive_name, payload, "image/png"))],
        )
        assert resp.status_code == 415
        assert "Archive files" in resp.json()["detail"]
        assert list(storage.storage_dir.iterdir()) == []

        # Corrupted explicit .zip upload also rejected cleanly with 400.
        bad_zip = client.post(
            "/api/upload",
            headers={"X-REFdeck-Token": token},
            files=[("files", ("corrupt.zip", b"PK\x03\x04bad", "application/zip"))],
        )
        assert bad_zip.status_code == 400
    finally:
        client.close()


def test_png_decompression_bomb_and_excessive_chunks_rejected(tmp_path: Path) -> None:
    token = generate_session_token()
    client, config, _ = make_test_client(tmp_path, token=token)
    try:
        # 1. PNG IHDR declares 4x4 RGB (expected raw = 4 * (1 + 12) = 52 bytes),
        # but zlib IDAT expands to 512 KB.
        ihdr = struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0)
        bomb_raw = b"\x00" * (512 * 1024)
        bomb_idat = zlib.compress(bomb_raw, level=9)

        def chunk(ctype: bytes, data: bytes) -> bytes:
            crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
            return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

        png_bomb = (
            b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", bomb_idat)
            + chunk(b"IEND", b"")
        )
        bomb_path = tmp_path / "bomb.png"
        bomb_path.write_bytes(png_bomb)
        with pytest.raises(UploadValidationError):
            validate_image_file(bomb_path, config)

        # 2. Excess chunk flood (> 4096 empty tEXt chunks).
        valid_row = b"\x00" + b"\x00\xff\x00" * 2
        ihdr2 = struct.pack(">IIBBBBB", 2, 1, 8, 2, 0, 0, 0)
        tiny_text = chunk(b"tEXt", b"k\x00v")
        chunk_flood_png = (
            b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", ihdr2)
            + (tiny_text * 4105)
            + chunk(b"IDAT", zlib.compress(valid_row))
            + chunk(b"IEND", b"")
        )
        flood_path = tmp_path / "flood.png"
        flood_path.write_bytes(chunk_flood_png)
        with pytest.raises(UploadValidationError):
            validate_image_file(flood_path, config)

        # 3. Excessive IHDR pixel count (16000x16000 = 256M pixels > 90M ceiling).
        ihdr_huge = struct.pack(">IIBBBBB", 16000, 16000, 8, 2, 0, 0, 0)
        huge_path = tmp_path / "huge_pixels.png"
        huge_path.write_bytes(
            b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", ihdr_huge)
            + chunk(b"IDAT", zlib.compress(b"\x00"))
            + chunk(b"IEND", b"")
        )
        with pytest.raises(UploadValidationError):
            validate_image_file(huge_path, config)

        # 4. Pillow DecompressionBombWarning treated as hard rejection when Pillow is installed.
        import refdeck.uploader as uploader_mod

        if uploader_mod._PILImage is not None:
            from io import BytesIO
            from refdeck.config import RefdeckConfig

            buf = BytesIO()
            uploader_mod._PILImage.new("RGB", (600, 600), (12, 34, 56)).save(buf, format="PNG")
            bomb_sample = tmp_path / "pil_limit.png"
            bomb_sample.write_bytes(buf.getvalue())
            tight_cfg = RefdeckConfig(
                project_dir=tmp_path,
                port=0,
                token=token,
                max_image_pixels=100_000,
            )
            with pytest.raises(UploadValidationError):
                uploader_mod._optional_pillow_verify(bomb_sample, "PNG", tight_cfg)
    finally:
        client.close()


def test_multiframe_gif_and_webp_bombs_rejected(tmp_path: Path) -> None:
    token = generate_session_token()
    client, config, _ = make_test_client(
        tmp_path,
        token=token,
        max_image_pixels=500,
    )
    try:
        # 6 frames of 10x10 = 600 pixels > limit (500 * 8 = 4000? Let's exceed 4000 with 90 frames of 10x10 = 9000 px).
        frame_block = (
            struct.pack("<BHHHHB", 0x2C, 0, 0, 10, 10, 0)
            + b"\x02\x02\x44\x01\x00"
        )
        gif_bomb = (
            b"GIF89a"
            + struct.pack("<HHBBB", 10, 10, 0x80, 0, 0)
            + b"\x00\x00\x00\xff\xff\xff"
            + (frame_block * 50)
            + b";"
        )
        gif_path = tmp_path / "bomb.gif"
        gif_path.write_bytes(gif_bomb)
        with pytest.raises(UploadValidationError):
            validate_image_file(gif_path, config)

        # WEBP multi-ANMF frame bomb exceeding max_image_pixels * 8.
        anmf_payload = (
            b"\x00\x00\x00"  # x
            + b"\x00\x00\x00"  # y
            + (99).to_bytes(3, "little")  # width - 1 => 100
            + (99).to_bytes(3, "little")  # height - 1 => 100
            + b"\x0a\x00\x00\x00"  # duration + flags (16 bytes total)
        )
        anmf_chunk = b"ANMF" + struct.pack("<I", len(anmf_payload)) + anmf_payload
        body = b"WEBP" + (anmf_chunk * 5)
        webp_bomb = b"RIFF" + struct.pack("<I", len(body)) + body
        webp_path = tmp_path / "bomb.webp"
        webp_path.write_bytes(webp_bomb)
        with pytest.raises(UploadValidationError):
            validate_image_file(webp_path, config)
    finally:
        client.close()


def test_total_request_limit_rejects_oversized_batch(tmp_path: Path) -> None:
    token = generate_session_token()
    client, _, storage = make_test_client(
        tmp_path,
        token=token,
        max_file_size_bytes=1024,
        max_files_per_request=2,
    )
    try:
        # max_request_bytes = 2 * 1024 + 2MB. Send > max_request_bytes in Content-Length.
        oversize = b"X" * (2 * 1024 * 1024 + 4096)
        resp = client.post(
            "/api/upload",
            headers={
                "X-REFdeck-Token": token,
                "Content-Type": "multipart/form-data; boundary=abc",
            },
            body=oversize,
        )
        assert resp.status_code == 413
        assert list(storage.storage_dir.iterdir()) == []
    finally:
        client.close()


def test_windows_path_sanitization_config_dir_and_clipboard_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Windows paths in client filenames strip directories cleanly.
    assert resolve_target_stem("C:\\Users\\Dev\\Screenshots\\checkout_page.png", True) == "checkout_page"
    assert resolve_target_stem("C:\\Users\\Dev\\Desktop\\con.png", True) is None

    # Windows APPDATA config path resolution (using PureWindowsPath on non-Windows hosts).
    from pathlib import PureWindowsPath
    import refdeck.config as cfg_mod

    monkeypatch.delenv("REFDECK_CONFIG_DIR", raising=False)
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setenv("APPDATA", "C:\\Users\\Dev\\AppData\\Roaming")
    monkeypatch.setattr(cfg_mod, "Path", PureWindowsPath)
    assert cfg_mod.get_user_config_dir() == PureWindowsPath("C:\\Users\\Dev\\AppData\\Roaming\\refdeck")

    # Windows clipboard fallback tries PowerShell cleanly when clip is absent.
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(shutil, "which", lambda cmd: None if cmd != "powershell" else "/bin/false")
    res = copy_text(str(tmp_path / "ref1.png"))
    assert res.success is False
    assert res.backend == "powershell"


def test_clean_server_shutdown_closes_socket(tmp_path: Path) -> None:
    storage = StorageManager(tmp_path)
    sock = bind_local_socket()
    port = int(sock.getsockname()[1])
    config = make_test_client(tmp_path, token=generate_session_token())
    # Close fixture server immediately and verify explicit shutdown helper directly.
    config[0].close()

    from refdeck.config import RefdeckConfig

    srv = create_server(
        RefdeckConfig(project_dir=tmp_path, port=port, token=generate_session_token()),
        storage=storage,
        prebound_socket=sock,
    )
    t = threading.Thread(target=lambda: srv.serve_forever(poll_interval=0.05), daemon=True)
    t.start()
    time.sleep(0.05)
    srv.shutdown()
    t.join(timeout=3.0)
    srv.server_close()

    # Bound port should be released again after server_close().
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("127.0.0.1", port))
    finally:
        probe.close()


def test_pure_python_validation_works_without_pillow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import refdeck.uploader as uploader_mod

    monkeypatch.setattr(uploader_mod, "_PILImage", None)
    monkeypatch.setattr(uploader_mod, "_PILImageFile", None)

    token = generate_session_token()
    client, config, _ = make_test_client(tmp_path, token=token)
    try:
        resp = client.post(
            "/api/upload",
            headers={"X-REFdeck-Token": token},
            files=[("files", ("desktop_ui.png", make_image_bytes("PNG"), "image/png"))],
        )
        assert resp.status_code == 200
        assert resp.json()["uploaded"][0]["name"] == "desktop_ui.png"

        # Decompression bomb still rejected without Pillow.
        ihdr = struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0)

        def chunk(ctype: bytes, data: bytes) -> bytes:
            crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
            return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

        bomb = (
            b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(b"\x00" * 65536))
            + chunk(b"IEND", b"")
        )
        bomb_file = tmp_path / "no_pil_bomb.png"
        bomb_file.write_bytes(bomb)
        with pytest.raises(UploadValidationError):
            validate_image_file(bomb_file, config)
    finally:
        client.close()
