"""Tests for reference image renaming (storage invariants and HTTP API)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from refdeck.security import generate_session_token
from refdeck.storage import (
    InvalidReferenceNameError,
    ReferenceConflictError,
    ReferenceNotFoundError,
    StorageManager,
    StorageSecurityError,
)
from tests.conftest import make_image_bytes, make_test_client, write_temp_image


def test_rename_preserves_extension_and_sanitizes_spaces(tmp_path: Path) -> None:
    storage = StorageManager(tmp_path)
    img_bytes = make_image_bytes("PNG", color=(10, 200, 120))
    saved = storage.commit_temp_file(write_temp_image(storage, img_bytes), ".png")
    assert saved.name == "ref1.png"

    renamed = storage.rename_reference("ref1.png", "  desktop ui layout  ")
    assert renamed.name == "desktop_ui_layout.png"
    assert renamed.relative_path == "refds/desktop_ui_layout.png"
    assert renamed.path == storage.storage_dir / "desktop_ui_layout.png"
    assert renamed.path.read_bytes() == img_bytes
    assert not (storage.storage_dir / "ref1.png").exists()


def test_rename_accepts_same_extension_and_jpeg_alias(tmp_path: Path) -> None:
    storage = StorageManager(tmp_path)
    r_png = storage.commit_temp_file(
        write_temp_image(storage, make_image_bytes("PNG")), ".png"
    )
    r_jpg = storage.commit_temp_file(
        write_temp_image(storage, make_image_bytes("JPEG")), ".jpg"
    )

    out_png = storage.rename_reference(r_png.name, "header_card.PNG")
    assert out_png.name == "header_card.png"

    out_jpg = storage.rename_reference(r_jpg.name, "mobile_shot.jpeg")
    assert out_jpg.name == "mobile_shot.jpg"


def test_rename_frees_sequential_slot_without_renaming_existing_files(
    tmp_path: Path,
) -> None:
    storage = StorageManager(tmp_path)
    r1 = storage.commit_temp_file(write_temp_image(storage, make_image_bytes("PNG")), ".png")
    r2 = storage.commit_temp_file(write_temp_image(storage, make_image_bytes("PNG")), ".png")
    r3 = storage.commit_temp_file(write_temp_image(storage, make_image_bytes("PNG")), ".png")
    assert (r1.name, r2.name, r3.name) == ("ref1.png", "ref2.png", "ref3.png")

    renamed = storage.rename_reference("ref2.png", "hero_banner")
    assert renamed.name == "hero_banner.png"
    assert (storage.storage_dir / "ref3.png").is_file()

    r4 = storage.commit_temp_file(write_temp_image(storage, make_image_bytes("WEBP")), ".webp")
    assert r4.name == "ref2.webp"
    names = [item.name for item in storage.list_references()]
    assert names == ["ref1.png", "ref2.webp", "ref3.png", "hero_banner.png"]


@pytest.mark.parametrize(
    "bad_target",
    [
        "",
        "   ",
        "../outside",
        "..\\outside",
        "/etc/passwd",
        "sub/dir",
        "name\x00.png",
        ".hidden",
        "foo..bar",
        "bad<script>",
        "cmd;ls",
        "CON",
        "nul.png",
        "COM1",
        "ref0",
        "ref01.png",
        "wrong.jpg",
        "payload.svg",
        "script.sh",
        "a" * 101,
    ],
)
def test_rename_rejects_invalid_and_traversal_targets(
    tmp_path: Path, bad_target: str
) -> None:
    storage = StorageManager(tmp_path)
    saved = storage.commit_temp_file(write_temp_image(storage, make_image_bytes("PNG")), ".png")

    with pytest.raises(InvalidReferenceNameError):
        storage.rename_reference(saved.name, bad_target)

    assert saved.path.is_file()


def test_rename_prevents_duplicates_and_case_collisions(tmp_path: Path) -> None:
    storage = StorageManager(tmp_path)
    storage.commit_temp_file(write_temp_image(storage, make_image_bytes("PNG")), ".png")
    storage.commit_temp_file(write_temp_image(storage, make_image_bytes("PNG")), ".png")
    storage.rename_reference("ref1.png", "Hero_Card")

    with pytest.raises(ReferenceConflictError):
        storage.rename_reference("ref2.png", "Hero_Card")

    with pytest.raises(ReferenceConflictError):
        storage.rename_reference("ref2.png", "hero_card")

    # Renaming a file to its own lowercase variant without colliding with another file works.
    updated = storage.rename_reference("Hero_Card.png", "hero_card")
    assert updated.name == "hero_card.png"
    assert (storage.storage_dir / "ref2.png").is_file()


def test_rename_missing_file_raises_not_found(tmp_path: Path) -> None:
    storage = StorageManager(tmp_path)
    with pytest.raises(ReferenceNotFoundError):
        storage.rename_reference("ref99.png", "anything")


def test_rename_blocks_symlink_escape_and_handles_no_os_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = StorageManager(tmp_path)
    outside = tmp_path / "outside.png"
    outside.write_bytes(make_image_bytes("PNG"))
    sym = storage.storage_dir / "ref1.png"
    sym.symlink_to(outside)

    with pytest.raises(StorageSecurityError):
        storage.rename_reference("ref1.png", "stolen")
    assert outside.is_file()

    # Verify fallback rename path when os.link is unavailable (Termux / Android behavior).
    monkeypatch.delattr(os, "link", raising=False)
    real = storage.commit_temp_file(write_temp_image(storage, make_image_bytes("PNG")), ".png")
    renamed = storage.rename_reference(real.name, "android_ui")
    assert renamed.name == "android_ui.png"
    assert renamed.path.is_file()
    assert not real.path.exists()


def test_rename_http_api_security_and_workflow(tmp_path: Path) -> None:
    token = generate_session_token()
    renamed_events: list[tuple[str, str]] = []
    client, config, storage = make_test_client(
        tmp_path,
        token=token,
        on_rename=lambda old_n, ref: renamed_events.append((old_n, ref.name)),
    )
    try:
        headers = {"X-REFdeck-Token": token}
        upload_resp = client.post(
            "/api/upload",
            headers=headers,
            files=[
                ("files", ("shot1.png", make_image_bytes("PNG"), "image/png")),
                ("files", ("shot2.png", make_image_bytes("PNG", color=(1, 2, 3)), "image/png")),
            ],
        )
        assert upload_resp.status_code == 200

        # Unauthenticated rename attempt -> 401.
        unauth = client.post(
            "/api/references/rename",
            headers={"Content-Type": "application/json"},
            body=json.dumps({"old_name": "ref1.png", "new_name": "hijacked"}).encode(),
        )
        assert unauth.status_code == 401

        # Cross-origin attempt -> 403.
        cross_origin = client.post(
            "/api/references/rename",
            headers={
                "X-REFdeck-Token": token,
                "Origin": "https://evil.example",
                "Content-Type": "application/json",
            },
            body=json.dumps({"old_name": "ref1.png", "new_name": "hijacked"}).encode(),
        )
        assert cross_origin.status_code == 403

        # Wrong HTTP method -> 405.
        bad_method = client.get("/api/references/rename", headers=headers)
        assert bad_method.status_code == 405

        # Conflict -> 409.
        conflict = client.post(
            "/api/references/rename",
            headers={
                "X-REFdeck-Token": token,
                "Origin": config.origin,
                "Sec-Fetch-Site": "same-origin",
                "Content-Type": "application/json",
            },
            body=json.dumps({"old_name": "ref1.png", "new_name": "ref2.png"}).encode(),
        )
        assert conflict.status_code == 409

        # Invalid extension change -> 400.
        bad_ext = client.post(
            "/api/references/rename",
            headers={
                "X-REFdeck-Token": token,
                "Origin": config.origin,
                "Content-Type": "application/json",
            },
            body=json.dumps({"old_name": "ref1.png", "new_name": "wrong.jpg"}).encode(),
        )
        assert bad_ext.status_code == 400

        # Valid rename -> 200.
        ok = client.post(
            "/api/references/rename",
            headers={
                "X-REFdeck-Token": token,
                "Origin": config.origin,
                "Sec-Fetch-Site": "same-origin",
                "Content-Type": "application/json",
            },
            body=json.dumps({"old_name": "ref1.png", "new_name": "checkout screen"}).encode(),
        )
        assert ok.status_code == 200
        ok_data = ok.json()["renamed"]
        assert ok_data["name"] == "checkout_screen.png"
        assert ok_data["path"] == str(storage.storage_dir / "checkout_screen.png")
        assert renamed_events == [("ref1.png", "checkout_screen.png")]

        # Listing reflects the new filename; deleting old filename fails with 404.
        listing = client.get("/api/references", headers=headers).json()["references"]
        assert [r["name"] for r in listing] == ["ref2.png", "checkout_screen.png"]
        assert client.delete("/api/references/ref1.png", headers=headers).status_code == 404
        assert (
            client.delete("/api/references/checkout_screen.png", headers=headers).status_code == 200
        )
    finally:
        client.close()
