"""Tests for HTTP upload workflow, format preservation, listing, and deletion."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path

from refdeck.config import TEMP_FILE_PREFIX
from refdeck.security import TOKEN_HEADER_NAME, generate_session_token
from refdeck.storage import ReferenceFile
from tests.conftest import make_image_bytes, make_test_client


def test_upload_all_supported_formats_preserves_original_bytes(tmp_path: Path) -> None:
    notified: list[list[ReferenceFile]] = []
    token = generate_session_token()
    client, config, storage = make_test_client(
        tmp_path, token=token, on_upload=lambda refs: notified.append(refs)
    )
    try:
        headers = {TOKEN_HEADER_NAME: config.token}
        samples = [
            ("shot.png", "image/png", make_image_bytes("PNG"), ".png"),
            ("photo.jpeg", "image/jpeg", make_image_bytes("JPEG"), ".jpg"),
            ("Screenshot_20261211.webp", "image/webp", make_image_bytes("WEBP"), ".webp"),
            ("image_1.gif", "image/gif", make_image_bytes("GIF"), ".gif"),
            ("10000123.bmp", "image/bmp", make_image_bytes("BMP"), ".bmp"),
        ]

        for idx, (fname, mime, raw_bytes, expected_ext) in enumerate(samples, start=1):
            resp = client.post(
                "/api/upload",
                headers=headers,
                files=[("files", (fname, raw_bytes, mime))],
            )
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["errors"] == []
            assert len(body["uploaded"]) == 1
            saved = body["uploaded"][0]
            assert saved["name"] == f"ref{idx}{expected_ext}"
            assert (storage.storage_dir / saved["name"]).read_bytes() == raw_bytes

        assert len(notified) == 5

        listing = client.get("/api/references", headers=headers)
        assert listing.status_code == 200
        assert [item["name"] for item in listing.json()["references"]] == [
            "ref1.png",
            "ref2.jpg",
            "ref3.webp",
            "ref4.gif",
            "ref5.bmp",
        ]
    finally:
        client.close()


def test_multi_file_upload_and_delete_refreshes_and_reuses_gap(tmp_path: Path) -> None:
    token = generate_session_token()
    client, config, storage = make_test_client(tmp_path, token=token)
    try:
        headers = {TOKEN_HEADER_NAME: config.token}
        png_bytes = make_image_bytes("PNG")
        jpg_bytes = make_image_bytes("JPEG")

        resp = client.post(
            "/api/upload",
            headers=headers,
            files=[
                ("files", ("a.png", png_bytes, "image/png")),
                ("files", ("b.jpg", jpg_bytes, "image/jpeg")),
                ("files", ("c.png", png_bytes, "image/png")),
            ],
        )
        assert resp.status_code == 200
        assert [u["name"] for u in resp.json()["uploaded"]] == [
            "ref1.png",
            "ref2.jpg",
            "ref3.png",
        ]

        del_resp = client.delete("/api/references/ref2.jpg", headers=headers)
        assert del_resp.status_code == 200
        assert del_resp.json()["deleted"]["name"] == "ref2.jpg"
        assert (storage.storage_dir / "ref3.png").read_bytes() == png_bytes

        webp_bytes = make_image_bytes("WEBP")
        next_resp = client.post(
            "/api/upload",
            headers=headers,
            files=[("files", ("d.webp", webp_bytes, "image/webp"))],
        )
        assert next_resp.status_code == 200
        assert next_resp.json()["uploaded"][0]["name"] == "ref2.webp"
    finally:
        client.close()


def test_partial_batch_keeps_valid_and_cleans_temp_files(tmp_path: Path) -> None:
    token = generate_session_token()
    client, config, storage = make_test_client(tmp_path, token=token)
    try:
        headers = {TOKEN_HEADER_NAME: config.token}
        png_bytes = make_image_bytes("PNG")
        resp = client.post(
            "/api/upload",
            headers=headers,
            files=[
                ("files", ("IMG_001.png", png_bytes, "image/png")),
                ("files", ("bad.png", b"not actually a png", "image/png")),
            ],
        )
        assert resp.status_code == 200
        data = resp.json()
        assert [u["name"] for u in data["uploaded"]] == ["ref1.png"]
        assert len(data["errors"]) == 1
        assert data["errors"][0]["original_name"] == "bad.png"

        leftover_tmps = [
            p for p in storage.storage_dir.iterdir() if p.name.startswith(TEMP_FILE_PREFIX)
        ]
        assert leftover_tmps == []
    finally:
        client.close()


def test_upload_succeeds_even_if_on_upload_callback_fails(tmp_path: Path) -> None:
    def broken_callback(_refs):
        raise RuntimeError("clipboard utility crashed")

    token = generate_session_token()
    client, config, _ = make_test_client(tmp_path, token=token, on_upload=broken_callback)
    try:
        headers = {TOKEN_HEADER_NAME: config.token}
        resp = client.post(
            "/api/upload",
            headers=headers,
            files=[("files", ("img.png", make_image_bytes("PNG"), "image/png"))],
        )
        assert resp.status_code == 200
        assert resp.json()["uploaded"][0]["name"] == "ref1.png"
    finally:
        client.close()


def test_concurrent_http_uploads_assign_unique_names(tmp_path: Path) -> None:
    token = generate_session_token()
    client, config, storage = make_test_client(tmp_path, token=token)
    try:
        headers = {TOKEN_HEADER_NAME: config.token}
        png_bytes = make_image_bytes("PNG")

        def do_upload(idx: int) -> str:
            r = client.post(
                "/api/upload",
                headers=headers,
                files=[("files", (f"img_{idx}.png", png_bytes, "image/png"))],
            )
            assert r.status_code == 200
            return r.json()["uploaded"][0]["name"]

        with ThreadPoolExecutor(max_workers=6) as pool:
            names = list(pool.map(do_upload, range(10)))

        assert len(set(names)) == 10
        assert sorted(int(n[3:-4]) for n in names) == list(range(1, 11))
        assert len(storage.list_references()) == 10
    finally:
        client.close()


def test_double_delete_returns_404_cleanly(tmp_path: Path) -> None:
    token = generate_session_token()
    client, config, _ = make_test_client(tmp_path, token=token)
    try:
        headers = {TOKEN_HEADER_NAME: config.token}
        resp = client.post(
            "/api/upload",
            headers=headers,
            files=[("files", ("shot.png", make_image_bytes("PNG"), "image/png"))],
        )
        assert resp.status_code == 200

        assert client.delete("/api/references/ref1.png", headers=headers).status_code == 200
        assert client.delete("/api/references/ref1.png", headers=headers).status_code == 404
    finally:
        client.close()


def test_chunked_transfer_and_split_boundary_multipart(tmp_path: Path) -> None:
    import socket

    token = generate_session_token()
    client, config, storage = make_test_client(tmp_path, token=token)
    try:
        png = make_image_bytes("PNG", size=(64, 48), noisy=True)
        boundary = "----SplitBoundaryXYZ"
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="files"; filename="IMG_999.png"\r\n'
            f"Content-Type: image/png\r\n\r\n"
        ).encode("utf-8") + png + f"\r\n--{boundary}--\r\n".encode("utf-8")

        # Send using Transfer-Encoding: chunked in tiny 19-byte chunks to split boundary!
        chunked_payload = bytearray()
        for i in range(0, len(body), 19):
            piece = body[i : i + 19]
            chunked_payload.extend(f"{len(piece):x}\r\n".encode("ascii"))
            chunked_payload.extend(piece)
            chunked_payload.extend(b"\r\n")
        chunked_payload.extend(b"0\r\n\r\n")

        raw_req = (
            f"POST /api/upload HTTP/1.1\r\n"
            f"Host: {config.host}:{config.port}\r\n"
            f"{TOKEN_HEADER_NAME}: {config.token}\r\n"
            f"Content-Type: multipart/form-data; boundary={boundary}\r\n"
            f"Transfer-Encoding: chunked\r\n"
            f"Connection: close\r\n\r\n"
        ).encode("ascii") + bytes(chunked_payload)

        with socket.create_connection((config.host, config.port), timeout=5.0) as s:
            s.sendall(raw_req)
            resp_raw = b""
            while True:
                buf = s.recv(4096)
                if not buf:
                    break
                resp_raw += buf

        assert b"200 OK" in resp_raw
        assert (storage.storage_dir / "ref1.png").read_bytes() == png
    finally:
        client.close()


def test_rename_move_and_delete_succeed_even_if_terminal_callbacks_fail(tmp_path: Path) -> None:
    def broken_callback(*_args):
        raise RuntimeError("terminal output crashed")

    token = generate_session_token()
    client, config, storage = make_test_client(
        tmp_path, token=token, on_rename=broken_callback, on_delete=broken_callback
    )
    try:
        headers = {TOKEN_HEADER_NAME: config.token, "Content-Type": "application/json"}
        upload = client.post(
            "/api/upload",
            headers={TOKEN_HEADER_NAME: config.token},
            files=[
                ("files", ("img.png", make_image_bytes("PNG"), "image/png")),
                ("files", ("img.png", make_image_bytes("PNG", color=(1, 2, 3)), "image/png")),
            ],
        )
        assert upload.status_code == 200, upload.text

        renamed = client.post(
            "/api/references/rename",
            headers=headers,
            body=json.dumps({"old_name": "ref1.png", "new_name": "hero"}).encode(),
        )
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["renamed"]["name"] == "hero.png"

        moved = client.post(
            "/api/references/move",
            headers=headers,
            body=json.dumps({"ref_key": "hero.png", "group": "ui"}).encode(),
        )
        assert moved.status_code == 200, moved.text
        assert moved.json()["moved"]["ref_key"] == "ui/hero.png"

        deleted = client.delete("/api/references/ref2.png", headers=headers)
        assert deleted.status_code == 200, deleted.text

        cleaned = client.post("/api/actions/clean", headers=headers, body=b'{"confirm": true}')
        assert cleaned.status_code == 200, cleaned.text
        assert cleaned.json()["deleted_count"] == 1
        assert storage.list_references() == []
    finally:
        client.close()


def test_markdown_link_embeds_images_and_links_other_files(tmp_path: Path) -> None:
    def ref(name: str, fmt: str, group: str = "") -> ReferenceFile:
        rel = f"refds/{group}/{name}" if group else f"refds/{name}"
        return ReferenceFile(
            name=name,
            index=None,
            relative_path=rel,
            path=tmp_path / rel,
            size_bytes=1,
            modified_at=0.0,
            group=group,
            fmt=fmt,
        )

    assert ref("banner.png", "PNG", "ui").markdown_link == "![banner](refds/ui/banner.png)"
    assert ref("logo.svg", "SVG").markdown_link == "![logo](refds/logo.svg)"
    assert ref("spec.pdf", "PDF").markdown_link == "[spec.pdf](refds/spec.pdf)"
    assert ref("notes.md", "MD").markdown_link == "[notes.md](refds/notes.md)"

    # The API exposes the same snippet the CLI copies.
    token = generate_session_token()
    client, config, _ = make_test_client(tmp_path, token=token)
    try:
        headers = {TOKEN_HEADER_NAME: config.token}
        resp = client.post(
            "/api/upload",
            headers=headers,
            files=[("files", ("desktop_ui.png", make_image_bytes("PNG"), "image/png"))],
        )
        assert resp.status_code == 200, resp.text
        saved = resp.json()["uploaded"][0]
        stem = saved["name"].rsplit(".", 1)[0]
        assert saved["markdown"] == f"![{stem}]({saved['relative_path']})"
    finally:
        client.close()
