"""Tests for rdlist, rdclean, rdconfig, rdclip CLI commands and web config APIs."""

from __future__ import annotations

import json
from pathlib import Path

from refdeck.config import load_user_settings
from refdeck.extra_cli import run_rdclean, run_rdclip, run_rdconfig, run_rdlist
from refdeck.security import TOKEN_HEADER_NAME, generate_session_token
from refdeck.storage import StorageManager
from tests.conftest import make_image_bytes, make_test_client, write_temp_image


def test_rdlist_and_rdclip_commands(tmp_path: Path, monkeypatch, capsys) -> None:
    # Empty directory without refds/ returns cleanly without creating refds/.
    assert run_rdlist(["--directory", str(tmp_path)]) == 0
    assert not (tmp_path / "refds").exists()
    assert "No references found" in capsys.readouterr().out

    storage = StorageManager(tmp_path)
    r1 = storage.commit_temp_file(write_temp_image(storage, make_image_bytes("PNG")), ".png")
    r2 = storage.commit_temp_file(write_temp_image(storage, make_image_bytes("JPEG")), ".jpg")

    assert run_rdlist(["--directory", str(tmp_path), "--paths"]) == 0
    out_paths = capsys.readouterr().out.strip().splitlines()
    assert out_paths == [str(r1.path), str(r2.path)]

    assert run_rdlist(["--directory", str(tmp_path), "--json"]) == 0
    parsed = json.loads(capsys.readouterr().out)
    assert [item["name"] for item in parsed] == ["ref1.png", "ref2.jpg"]

    copied: list[str] = []
    monkeypatch.setattr(
        "refdeck.extra_cli.copy_text",
        lambda txt: copied.append(txt) or type("Res", (), {"success": True, "backend": "mock"})(),
    )
    assert run_rdclip(["--directory", str(tmp_path), "ref1.png"]) == 0
    assert copied[-1] == str(r1.path)

    assert run_rdclip(["--directory", str(tmp_path), "--all"]) == 0
    assert copied[-1] == f"{r1.path}\n{r2.path}"


def test_rdclean_deletes_only_managed_files_safely(tmp_path: Path, capsys) -> None:
    storage = StorageManager(tmp_path)
    outside = tmp_path / "keep.txt"
    outside.write_text("safe", encoding="utf-8")
    (storage.storage_dir / "ref9.png").symlink_to(outside)

    storage.commit_temp_file(write_temp_image(storage, make_image_bytes("PNG")), ".png")
    storage.commit_temp_file(write_temp_image(storage, make_image_bytes("JPEG")), ".jpg")

    # Deleting specific file works, traversal fails.
    assert run_rdclean(["--directory", str(tmp_path), "ref1.png"]) == 0
    assert not (storage.storage_dir / "ref1.png").exists()
    assert run_rdclean(["--directory", str(tmp_path), "../keep.txt"]) == 1
    assert outside.read_text(encoding="utf-8") == "safe"

    # --all --yes clears ref2.jpg while leaving symlink target untouched.
    assert run_rdclean(["--directory", str(tmp_path), "--all", "--yes"]) == 0
    assert storage.list_references() == []
    assert outside.read_text(encoding="utf-8") == "safe"


def test_rdconfig_show_set_and_reset(capsys) -> None:
    assert run_rdconfig(["set", "auto_clipboard", "OFF"]) == 0
    assert load_user_settings()["auto_clipboard"] is False

    assert run_rdconfig(["set", "max_file_size_mb", "25"]) == 0
    assert load_user_settings()["max_file_size_mb"] == 25

    # Out-of-bounds value rejected.
    assert run_rdconfig(["set", "max_file_size_mb", "999"]) == 1
    assert load_user_settings()["max_file_size_mb"] == 25

    capsys.readouterr()
    assert run_rdconfig(["--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["auto_clipboard"] is False
    assert data["max_file_size_mb"] == 25

    assert run_rdconfig(["reset"]) == 0
    assert load_user_settings()["auto_clipboard"] is True
    assert load_user_settings()["max_file_size_mb"] == 15


def test_web_config_and_action_endpoints_enforce_auth_and_update_live(tmp_path: Path) -> None:
    token = generate_session_token()
    client, config, storage = make_test_client(tmp_path, token=token)
    try:
        headers = {
            TOKEN_HEADER_NAME: token,
            "Origin": config.origin,
            "Sec-Fetch-Site": "same-origin",
            "Content-Type": "application/json",
        }

        # Auth and cross-origin checks enforced on /api/config and /api/actions/*.
        assert client.get("/api/config").status_code == 401
        assert (
            client.post(
                "/api/config",
                headers={"Origin": "https://evil.example", TOKEN_HEADER_NAME: token},
                body=b'{"rename_enabled": false}',
            ).status_code
            == 403
        )

        # Update config from UI endpoint.
        resp = client.post(
            "/api/config",
            headers=headers,
            body=json.dumps({"rename_enabled": False, "max_file_size_mb": 10}).encode("utf-8"),
        )
        assert resp.status_code == 200
        assert resp.json()["settings"]["rename_enabled"] is False
        assert resp.json()["settings"]["max_file_size_mb"] == 10

        # Invalid setting rejected cleanly with 400.
        bad = client.post(
            "/api/config",
            headers=headers,
            body=b'{"max_file_size_mb": 500}',
        )
        assert bad.status_code == 400

        # Upload random filename while rename_enabled=False -> preserved!
        up = client.post(
            "/api/upload",
            headers={
                TOKEN_HEADER_NAME: token,
                "Origin": config.origin,
                "Sec-Fetch-Site": "same-origin",
            },
            files=[("files", ("IMG_5555.png", make_image_bytes("PNG"), "image/png"))],
        )
        assert up.status_code == 200
        assert up.json()["uploaded"][0]["name"] == "IMG_5555.png"

        # Gitignore action works.
        gi = client.post("/api/actions/gitignore", headers=headers, body=b"{}")
        assert gi.status_code == 200
        assert (tmp_path / ".gitignore").read_text(encoding="utf-8") == "refds/\n"

        # Clean action requires confirm=true.
        unconfirmed = client.post("/api/actions/clean", headers=headers, body=b"{}")
        assert unconfirmed.status_code == 400
        confirmed = client.post(
            "/api/actions/clean",
            headers=headers,
            body=b'{"confirm": true}',
        )
        assert confirmed.status_code == 200
        assert confirmed.json()["deleted_count"] == 1
        assert storage.list_references() == []

        # Reset defaults works.
        reset_resp = client.post("/api/config", headers=headers, body=b'{"reset": true}')
        assert reset_resp.status_code == 200
        assert reset_resp.json()["settings"]["rename_enabled"] is True
    finally:
        client.close()
