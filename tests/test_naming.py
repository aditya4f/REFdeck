"""Tests for smart filename preservation, sanitization, and `rdrename ON/OFF`."""

from __future__ import annotations

from pathlib import Path

from refdeck.config import get_rename_enabled, set_rename_enabled
from refdeck.naming import resolve_target_stem, sanitize_stem, should_rename_filename
from refdeck.rename_cli import run_rdrename
from refdeck.security import TOKEN_HEADER_NAME, generate_session_token
from tests.conftest import make_image_bytes, make_test_client


def test_meaningful_filenames_are_preserved_and_random_renamed() -> None:
    meaningful = [
        "desktop_ui.png",
        "login-form.jpg",
        "DesktopUI.png",
        "error_404.png",
        "checkout_modal_v2.webp",
        "dashboard.png",
        "nav_bar_fix.jpg",
    ]
    for fname in meaningful:
        assert should_rename_filename(fname) is False, f"Expected keep for {fname}"

    random_or_generic = [
        "IMG_20261211_143012.jpg",
        "IMG-20261211-WA0001.jpg",
        "Screenshot_2026-12-11-14-30-00.png",
        "Screenshot from 2026-12-11 14-30-12.png",
        "PXL_20261211_123456789.jpg",
        "WhatsApp Image 2026-12-11 at 14.20.00.jpeg",
        "received_8472910472.png",
        "1000048291.jpg",
        "550e8400-e29b-41d4-a716-446655440000.png",
        "8f3a2b1c9d0e.png",
        "xk9m2p7q4w.png",
        "kjhfsdkjhf.png",
        "image (1).png",
        "untitled.png",
        "photo.jpg",
        "a.png",
        "ref1.png",
    ]
    for fname in random_or_generic:
        assert should_rename_filename(fname) is True, f"Expected rename for {fname}"


def test_sanitize_stem_blocks_traversal_and_reserved_names() -> None:
    assert sanitize_stem("../../etc/desktop_ui.png") == "desktop_ui"
    assert sanitize_stem(r"C:\Users\dev\login form!.png") == "login_form"
    assert sanitize_stem(".env.png") == "env"
    assert sanitize_stem(".png") is None
    assert sanitize_stem("...") is None
    assert sanitize_stem("CON.png") is None
    assert sanitize_stem("refdeck_tmp_123.png") is None


def test_rdrename_cli_toggles_on_and_off(capsys) -> None:
    assert get_rename_enabled() is True
    assert run_rdrename([]) == 0
    assert "ON" in capsys.readouterr().out

    assert run_rdrename(["OFF"]) == 0
    assert "OFF" in capsys.readouterr().out
    assert get_rename_enabled() is False

    assert run_rdrename(["on"]) == 0
    assert "ON" in capsys.readouterr().out
    assert get_rename_enabled() is True

    assert run_rdrename(["maybe"]) == 1


def test_upload_respects_smart_naming_and_rdrename_toggle(tmp_path: Path) -> None:
    token = generate_session_token()
    client, _, storage = make_test_client(tmp_path, token=token)
    try:
        headers = {TOKEN_HEADER_NAME: token}
        png = make_image_bytes("PNG")
        jpg = make_image_bytes("JPEG")

        r1 = client.post(
            "/api/upload",
            headers=headers,
            files=[("files", ("desktop_ui.jpg", png, "image/jpeg"))],
        )
        assert r1.status_code == 200
        assert r1.json()["uploaded"][0]["name"] == "desktop_ui.png"

        r2 = client.post(
            "/api/upload",
            headers=headers,
            files=[("files", ("desktop_ui.png", png, "image/png"))],
        )
        assert r2.status_code == 200
        assert r2.json()["uploaded"][0]["name"] == "desktop_ui_2.png"

        r3 = client.post(
            "/api/upload",
            headers=headers,
            files=[("files", ("IMG_20261211_143012.jpg", jpg, "image/jpeg"))],
        )
        assert r3.status_code == 200
        assert r3.json()["uploaded"][0]["name"] == "ref1.jpg"

        set_rename_enabled(False)
        r4 = client.post(
            "/api/upload",
            headers=headers,
            files=[("files", ("IMG_20261211_999999.jpg", jpg, "image/jpeg"))],
        )
        assert r4.status_code == 200
        assert r4.json()["uploaded"][0]["name"] == "IMG_20261211_999999.jpg"

        listing = client.get("/api/references", headers=headers).json()["references"]
        assert [item["name"] for item in listing] == [
            "ref1.jpg",
            "desktop_ui.png",
            "desktop_ui_2.png",
            "IMG_20261211_999999.jpg",
        ]
        assert client.delete("/api/references/desktop_ui.png", headers=headers).status_code == 200
        assert not (storage.storage_dir / "desktop_ui.png").exists()
    finally:
        client.close()


def test_resolve_target_stem_respects_mode() -> None:
    assert resolve_target_stem("IMG_1234.png", rename_enabled=True) is None
    assert resolve_target_stem("IMG_1234.png", rename_enabled=False) == "IMG_1234"
    assert resolve_target_stem("desktop_ui.png", rename_enabled=True) == "desktop_ui"
    assert resolve_target_stem("desktop_ui.png", rename_enabled=False) == "desktop_ui"
