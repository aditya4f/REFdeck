"""Adversarial security tests for auth, origin/CSRF, upload validation, and containment."""

from __future__ import annotations

from pathlib import Path
import struct

from refdeck.config import TEMP_FILE_PREFIX
from refdeck.security import TOKEN_HEADER_NAME, generate_session_token
from tests.conftest import make_image_bytes, make_test_client


def test_missing_and_invalid_authentication_rejected(tmp_path: Path) -> None:
    client, config, _ = make_test_client(tmp_path, token=generate_session_token())
    try:
        png = make_image_bytes("PNG")

        assert client.get("/api/session").status_code == 401
        assert client.get("/api/references").status_code == 401
        assert (
            client.post(
                "/api/upload",
                files=[("files", ("a.png", png, "image/png"))],
            ).status_code
            == 401
        )
        assert client.delete("/api/references/ref1.png").status_code == 401

        bad_headers = {TOKEN_HEADER_NAME: "wrong-token"}
        assert client.get("/api/references", headers=bad_headers).status_code == 401
        assert client.get(f"/api/references?token={config.token}").status_code == 401

        # Alternate HTTP methods (including non-standard WebDAV methods) cannot bypass auth.
        for method in ("PUT", "PATCH", "OPTIONS", "HEAD", "PROPFIND"):
            resp = client.request(method, "/api/references")
            assert resp.status_code == 401

        assert (
            client.get(
                "/api/session",
                headers={"Authorization": f"Bearer {config.token}"},
            ).status_code
            == 200
        )
        assert (
            client.get(
                "/api/references",
                headers={TOKEN_HEADER_NAME: config.token},
            ).status_code
            == 200
        )
    finally:
        client.close()


def test_origin_host_and_security_headers_enforced(tmp_path: Path) -> None:
    client, config, _ = make_test_client(tmp_path, token=generate_session_token())
    try:
        auth = {TOKEN_HEADER_NAME: config.token}

        for bad_origin in (
            "https://evil.example",
            "http://127.0.0.1:9999",
            f"http://localhost:{config.port}",
            "null",
        ):
            resp = client.post(
                "/api/upload",
                headers={**auth, "Origin": bad_origin},
                files=[("files", ("a.png", make_image_bytes("PNG"), "image/png"))],
            )
            assert resp.status_code == 403
            assert config.token not in resp.text

        resp_fetch = client.delete(
            "/api/references/ref1.png",
            headers={**auth, "Sec-Fetch-Site": "cross-site"},
        )
        assert resp_fetch.status_code == 403

        resp_host = client.get(
            "/api/references",
            headers={**auth, "Host": f"rebind.attacker.example:{config.port}"},
        )
        assert resp_host.status_code == 403

        resp_ok = client.post(
            "/api/upload",
            headers={**auth, "Origin": config.origin, "Sec-Fetch-Site": "same-origin"},
            files=[("files", ("a.png", make_image_bytes("PNG"), "image/png"))],
        )
        assert resp_ok.status_code == 200

        home = client.get("/")
        assert home.status_code == 200
        assert home.headers["x-content-type-options"] == "nosniff"
        assert home.headers["x-frame-options"] == "DENY"
        assert home.headers["referrer-policy"] == "no-referrer"
        assert home.headers["cache-control"] == "no-store"
        assert "frame-ancestors 'none'" in home.headers["content-security-policy"]
        assert home.headers.get("access-control-allow-origin") != "*"
    finally:
        client.close()


def test_mime_spoofing_and_unsupported_formats_rejected(tmp_path: Path) -> None:
    client, config, storage = make_test_client(tmp_path, token=generate_session_token())
    try:
        auth = {TOKEN_HEADER_NAME: config.token}

        adversarial_payloads = [
            ("evil.png", "image/png", b"<svg onload=alert(1)></svg>"),
            ("shell.jpg", "image/jpeg", b"#!/bin/sh\nrm -rf /\n"),
            ("page.webp", "image/webp", b"<html><script>alert(1)</script></html>"),
            ("doc.gif", "image/gif", b"%PDF-1.7\n..."),
            ("empty.png", "image/png", b""),
        ]

        for fname, mime, data in adversarial_payloads:
            resp = client.post(
                "/api/upload",
                headers=auth,
                files=[("files", (fname, data, mime))],
            )
            assert resp.status_code in (400, 415)
            assert str(tmp_path) not in resp.text

        assert storage.list_references() == []

        # Spoofed extension on valid JPEG bytes uses validated format (.jpg), not .png!
        jpg_bytes = make_image_bytes("JPEG")
        resp = client.post(
            "/api/upload",
            headers=auth,
            files=[("files", ("actually_jpeg.png", jpg_bytes, "image/png"))],
        )
        assert resp.status_code == 200
        assert resp.json()["uploaded"][0]["name"] == "actually_jpeg.jpg"

        resp_seq = client.post(
            "/api/upload",
            headers=auth,
            files=[("files", ("IMG_1234.png", jpg_bytes, "image/png"))],
        )
        assert resp_seq.status_code == 200
        assert resp_seq.json()["uploaded"][0]["name"] == "ref1.jpg"
    finally:
        client.close()


def test_malformed_and_truncated_images_rejected(tmp_path: Path) -> None:
    client, config, storage = make_test_client(tmp_path, token=generate_session_token())
    try:
        auth = {TOKEN_HEADER_NAME: config.token}

        valid_png = make_image_bytes("PNG", size=(32, 32))
        truncated_png = valid_png[: len(valid_png) // 2]
        corrupted_ihdr = b"\x89PNG\r\n\x1a\n" + b"\x00" * 30

        valid_jpg = make_image_bytes("JPEG", size=(32, 32))
        truncated_jpg = valid_jpg[: len(valid_jpg) // 2]

        valid_gif = make_image_bytes("GIF", size=(24, 18))
        truncated_gif = valid_gif[:-2]

        for fname, mime, payload in (
            ("trunc.png", "image/png", truncated_png),
            ("bad_ihdr.png", "image/png", corrupted_ihdr),
            ("trunc.jpg", "image/jpeg", truncated_jpg),
            ("trunc.gif", "image/gif", truncated_gif),
            ("fake_webp.webp", "image/webp", b"RIFF\x10\x00\x00\x00WEBPcorrupt"),
            ("fake_bmp.bmp", "image/bmp", b"BM" + b"\x00" * 40),
        ):
            resp = client.post(
                "/api/upload",
                headers=auth,
                files=[("files", (fname, payload, mime))],
            )
            assert resp.status_code == 400, f"Expected 400 for {fname}, got {resp.status_code}"
        assert storage.list_references() == []
    finally:
        client.close()


def test_decompression_bomb_dimensions_rejected(tmp_path: Path) -> None:
    client, config, storage = make_test_client(
        tmp_path,
        token=generate_session_token(),
        max_image_width=1000,
        max_image_height=1000,
        max_image_pixels=500_000,
    )
    try:
        auth = {TOKEN_HEADER_NAME: config.token}

        import zlib

        png = bytearray(make_image_bytes("PNG", size=(8, 8)))
        struct.pack_into(">II", png, 16, 20000, 20000)
        struct.pack_into(">I", png, 29, zlib.crc32(png[12:29]) & 0xFFFFFFFF)

        gif = bytearray(make_image_bytes("GIF", size=(8, 8)))
        struct.pack_into("<HH", gif, 6, 20000, 20000)

        bmp = bytearray(make_image_bytes("BMP", size=(8, 8)))
        struct.pack_into("<ii", bmp, 18, 20000, 20000)

        for fname, mime, payload in (
            ("bomb.png", "image/png", bytes(png)),
            ("bomb.gif", "image/gif", bytes(gif)),
            ("bomb.bmp", "image/bmp", bytes(bmp)),
        ):
            resp = client.post(
                "/api/upload",
                headers=auth,
                files=[("files", (fname, payload, mime))],
            )
            assert resp.status_code == 400
            assert "dimension" in resp.json()["detail"].lower() or "limit" in resp.json()["detail"].lower()

        pixel_bomb = make_image_bytes("PNG", size=(800, 800))
        resp_px = client.post(
            "/api/upload",
            headers=auth,
            files=[("files", ("pixels.png", pixel_bomb, "image/png"))],
        )
        assert resp_px.status_code == 400
        assert storage.list_references() == []
    finally:
        client.close()


def test_referer_and_request_body_size_cap_enforced(tmp_path: Path) -> None:
    client, config, _ = make_test_client(
        tmp_path,
        token=generate_session_token(),
        max_file_size_bytes=1024,
        max_files_per_request=1,
    )
    try:
        auth = {TOKEN_HEADER_NAME: config.token}

        resp_ref = client.post(
            "/api/upload",
            headers={**auth, "Referer": "https://evil.example/steal"},
            files=[("files", ("a.png", make_image_bytes("PNG"), "image/png"))],
        )
        assert resp_ref.status_code == 403

        huge_payload = b"\x89PNG\r\n\x1a\n" + (b"\x00" * (config.max_request_bytes + 4096))
        resp_big = client.post(
            "/api/upload",
            headers=auth,
            files=[("files", ("giant.png", huge_payload, "image/png"))],
        )
        assert resp_big.status_code == 413
    finally:
        client.close()


def test_oversized_upload_and_too_many_files_rejected(tmp_path: Path) -> None:
    client, config, storage = make_test_client(
        tmp_path,
        token=generate_session_token(),
        max_file_size_bytes=2048,
        max_files_per_request=2,
    )
    try:
        auth = {TOKEN_HEADER_NAME: config.token}

        big_png = make_image_bytes("PNG", size=(128, 128), noisy=True)
        assert len(big_png) > 2048

        resp = client.post(
            "/api/upload",
            headers=auth,
            files=[("files", ("huge.png", big_png, "image/png"))],
        )
        assert resp.status_code == 413

        small_png = make_image_bytes("PNG", size=(8, 8))
        resp_many = client.post(
            "/api/upload",
            headers=auth,
            files=[
                ("files", ("1.png", small_png, "image/png")),
                ("files", ("2.png", small_png, "image/png")),
                ("files", ("3.png", small_png, "image/png")),
            ],
        )
        assert resp_many.status_code == 400

        leftover_tmps = [
            p for p in storage.storage_dir.iterdir() if p.name.startswith(TEMP_FILE_PREFIX)
        ]
        assert leftover_tmps == []
    finally:
        client.close()


def test_path_traversal_and_symlink_deletion_rejected(tmp_path: Path) -> None:
    client, config, storage = make_test_client(tmp_path, token=generate_session_token())
    try:
        auth = {TOKEN_HEADER_NAME: config.token}

        outside_file = tmp_path / "important.txt"
        outside_file.write_text("keep me", encoding="utf-8")
        (storage.storage_dir / "ref1.png").symlink_to(outside_file)

        for target in (
            "ref1.png",
            "..%2Fimportant.txt",
            "subdir/ref1.png",
            ".gitignore",
            "ref0.png",
        ):
            resp = client.delete(f"/api/references/{target}", headers=auth)
            assert resp.status_code in (400, 404)
            assert str(tmp_path) not in resp.text

        assert outside_file.read_text(encoding="utf-8") == "keep me"
    finally:
        client.close()


def test_web_ui_uses_strict_accept_and_blocks_static_traversal(tmp_path: Path) -> None:
    client, _, _ = make_test_client(tmp_path, token=generate_session_token())
    try:
        html = client.get("/")
        assert html.status_code == 200
        assert 'accept="image/png,image/jpeg,image/webp,image/gif,image/bmp' in html.text
        assert "refds/" in html.text
        assert 'id="panel-config"' in html.text
        assert "https://" not in html.text

        assert client.get("/static/style.css").status_code == 200
        assert client.get("/static/app.js").status_code == 200
        assert client.get("/static/..%2Fcli.py").status_code == 404
        assert client.get("/static/secret.txt").status_code == 404
    finally:
        client.close()


def test_mobile_browser_navigation_and_fetch_metadata_workflow(tmp_path: Path) -> None:
    token = generate_session_token()
    client, config, storage = make_test_client(tmp_path, token=token)
    try:
        brave_android_ua = (
            "Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36"
        )

        # 1. Top-level mobile browser navigation (`Sec-Fetch-Site: none`, no Origin).
        nav_resp = client.get(
            f"/?token={token}",
            headers={
                "User-Agent": brave_android_ua,
                "Sec-Fetch-Site": "none",
                "Sec-Fetch-Mode": "navigate",
                "Sec-Fetch-Dest": "document",
                "Referer": "android-app://com.termux/",
            },
        )
        assert nav_resp.status_code == 200
        assert "REFdeck" in nav_resp.text

        # 2. Static assets loaded from the rendered upload page (`Sec-Fetch-Site: same-origin`).
        for asset in ("/static/style.css", "/static/app.js"):
            asset_resp = client.get(
                asset,
                headers={
                    "User-Agent": brave_android_ua,
                    "Sec-Fetch-Site": "same-origin",
                    "Referer": f"{config.origin}/",
                },
            )
            assert asset_resp.status_code == 200

        # 3. Cross-site iframe / fetch / script probes against UI routes are still blocked.
        iframe_probe = client.get(
            "/",
            headers={
                "Sec-Fetch-Site": "cross-site",
                "Sec-Fetch-Mode": "navigate",
                "Sec-Fetch-Dest": "iframe",
            },
        )
        assert iframe_probe.status_code == 403

        cors_probe = client.get(
            "/",
            headers={
                "Origin": "https://evil.example",
                "Sec-Fetch-Site": "cross-site",
                "Sec-Fetch-Mode": "cors",
                "Sec-Fetch-Dest": "empty",
            },
        )
        assert cors_probe.status_code == 403

        static_probe = client.get(
            "/static/app.js",
            headers={
                "Sec-Fetch-Site": "cross-site",
                "Sec-Fetch-Dest": "script",
            },
        )
        assert static_probe.status_code == 403

        # 4. Authenticated mobile API calls: missing Origin on GET + same-origin Fetch Metadata.
        session_resp = client.get(
            "/api/session",
            headers={
                "User-Agent": brave_android_ua,
                TOKEN_HEADER_NAME: token,
                "Sec-Fetch-Site": "same-origin",
                "Referer": f"{config.origin}/",
            },
        )
        assert session_resp.status_code == 200

        # 5. State-changing API requests reject Sec-Fetch-Site: none / same-site / cross-site.
        for bad_site in ("none", "same-site", "cross-site"):
            bad_api = client.post(
                "/api/upload",
                headers={
                    TOKEN_HEADER_NAME: token,
                    "Sec-Fetch-Site": bad_site,
                },
                files=[("files", ("IMG_1.png", make_image_bytes("PNG"), "image/png"))],
            )
            assert bad_api.status_code == 403

        # 6. Legitimate mobile browser upload (with Origin & same-origin, and missing Origin fallback).
        up_resp = client.post(
            "/api/upload",
            headers={
                "User-Agent": brave_android_ua,
                TOKEN_HEADER_NAME: token,
                "Origin": config.origin,
                "Sec-Fetch-Site": "same-origin",
                "Sec-Fetch-Mode": "cors",
            },
            files=[("files", ("IMG_20261211_1530.png", make_image_bytes("PNG"), "image/png"))],
        )
        assert up_resp.status_code == 200
        assert up_resp.json()["uploaded"][0]["name"] == "ref1.png"
        assert (storage.storage_dir / "ref1.png").is_file()

        # Even if a privacy browser omits Origin on same-origin POST, Sec-Fetch-Site: same-origin + token succeeds.
        up_no_origin = client.post(
            "/api/upload",
            headers={
                "User-Agent": brave_android_ua,
                TOKEN_HEADER_NAME: token,
                "Sec-Fetch-Site": "same-origin",
            },
            files=[("files", ("IMG_20261211_1531.png", make_image_bytes("PNG"), "image/png"))],
        )
        assert up_no_origin.status_code == 200
        assert up_no_origin.json()["uploaded"][0]["name"] == "ref2.png"

        # 7. Unauthorized API request still returns 401 even with same-origin Fetch Metadata.
        unauth_resp = client.get(
            "/api/references",
            headers={"Sec-Fetch-Site": "same-origin"},
        )
        assert unauth_resp.status_code == 401
    finally:
        client.close()
