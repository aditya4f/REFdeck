"""Tests for REFdeck CLI formatting, NO_COLOR fallback, narrow terminals, and --verbose."""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from refdeck import cli
from refdeck.extra_cli import run_rdclean, run_rdconfig, run_rdlist
from refdeck.rename_cli import run_rdrename
from refdeck.security import TOKEN_HEADER_NAME, generate_session_token
from refdeck.storage import StorageManager
from refdeck.term import TerminalStyle, format_kv_line, supports_color
from tests.conftest import make_image_bytes, make_test_client, write_temp_image


class _FakeTTY(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_color_detection_respects_no_color_dumb_and_tty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tty_stream = _FakeTTY()
    pipe_stream = io.StringIO()

    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    monkeypatch.delenv("CLICOLOR", raising=False)
    monkeypatch.delenv("CLICOLOR_FORCE", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")

    assert supports_color(tty_stream) is True
    assert supports_color(pipe_stream) is False

    # NO_COLOR disables color even when TTY or FORCE_COLOR is set.
    monkeypatch.setenv("NO_COLOR", "1")
    assert supports_color(tty_stream) is False
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert supports_color(tty_stream) is False

    # TERM=dumb disables color cleanly.
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    monkeypatch.setenv("TERM", "dumb")
    assert supports_color(tty_stream) is False

    # Plain style emits zero escape codes.
    plain = TerminalStyle(pipe_stream, force_color=False)
    assert plain.green("running") == "running"
    colored = TerminalStyle(tty_stream, force_color=True)
    assert "\x1b[" in colored.green("running")


def test_narrow_terminal_formatting_keeps_full_paths_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    style = TerminalStyle(force_color=False)

    narrow_lines = format_kv_line(
        "Project",
        "/data/data/com.termux/files/home/projects/demo-app",
        style=style,
        width=42,
    )
    assert len(narrow_lines) == 2
    assert "/data/data/com.termux/files/home/projects/demo-app" in narrow_lines[1]

    storage = StorageManager(tmp_path)
    saved = storage.commit_temp_file(write_temp_image(storage, make_image_bytes("PNG")), ".png")
    monkeypatch.setattr("refdeck.extra_cli.terminal_width", lambda: 42)
    assert run_rdlist(["--directory", str(tmp_path)]) == 0
    list_out = capsys.readouterr().out
    assert "ref1.png" in list_out
    assert str(saved.path) in list_out

    monkeypatch.setattr("refdeck.extra_cli.terminal_width", lambda: 42)
    assert run_rdconfig(["commands"]) == 0
    cmd_out = capsys.readouterr().out
    assert "refdeck" in cmd_out
    assert "Launch local upload server" in cmd_out


def test_cli_hides_tracebacks_by_default_and_shows_with_verbose(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def boom(*_args, **_kwargs):
        raise RuntimeError("simulated disk breakdown")

    monkeypatch.setattr(cli, "StorageManager", boom)
    rc = cli.run_cli([])
    err_normal = capsys.readouterr().err
    assert rc == 1
    assert "error:" in err_normal
    assert "simulated disk breakdown" in err_normal
    assert "--verbose" in err_normal
    assert "Traceback (most recent call last)" not in err_normal

    rc_v = cli.run_cli(["--verbose"])
    err_verbose = capsys.readouterr().err
    assert rc_v == 1
    assert "RuntimeError: simulated disk breakdown" in err_verbose
    assert "Traceback (most recent call last)" in err_verbose


def test_cli_verbose_startup_and_command_error_hints(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setattr(cli, "serve_until_interrupted", lambda srv: srv.server_close())

    rc = cli.run_cli(["--directory", str(tmp_path), "--no-browser", "--verbose"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "Limits" in out
    assert "files/batch" in out
    assert "Upload URL:" in out
    assert "\x1b[" not in out

    # Non-existent project directory produces actionable error + hint.
    rc_missing = cli.run_cli(["--directory", str(tmp_path / "does_not_exist"), "--no-browser"])
    err_missing = capsys.readouterr().err
    assert rc_missing == 1
    assert "error:" in err_missing
    assert "hint:" in err_missing

    # Invalid rdrename mode produces clear error + hint.
    assert run_rdrename(["INVALID"]) == 1
    assert "hint:" in capsys.readouterr().err

    # Missing directory on rdclean produces actionable hint.
    assert run_rdclean(["--directory", str(tmp_path / "empty_proj"), "ref1.png"]) == 1
    assert "hint:" in capsys.readouterr().err


def test_server_event_callbacks_report_failures_renames_and_deletes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setattr(
        "refdeck.cli.copy_text",
        lambda _payload: type("ClipRes", (), {"success": True, "backend": "mock", "error": None})(),
    )
    token = generate_session_token()
    client, config, storage = make_test_client(
        tmp_path,
        token=token,
        on_upload=cli._handle_uploaded_files,
        on_upload_error=cli._handle_upload_errors,
        on_rename=cli._handle_renamed_file,
        on_delete=cli._handle_deleted_files,
    )
    try:
        headers = {
            TOKEN_HEADER_NAME: token,
            "Origin": config.origin,
            "Sec-Fetch-Site": "same-origin",
        }
        # 1. Successful upload
        ok_up = client.post(
            "/api/upload",
            headers=headers,
            files=[("files", ("shot.png", make_image_bytes("PNG"), "image/png"))],
        )
        assert ok_up.status_code == 200

        # 2. Failed upload triggers terminal upload failure message.
        bad_up = client.post(
            "/api/upload",
            headers=headers,
            files=[("files", ("bad.png", b"not-an-image-payload", "image/png"))],
        )
        assert bad_up.status_code == 415

        # 3. Rename triggers terminal rename feedback.
        ren = client.post(
            "/api/references/rename",
            headers={**headers, "Content-Type": "application/json"},
            body=b'{"old_name": "ref1.png", "new_name": "login_ui"}',
        )
        assert ren.status_code == 200

        # 4. Delete triggers terminal delete feedback.
        dele = client.delete("/api/references/login_ui.png", headers=headers)
        assert dele.status_code == 200

        captured = capsys.readouterr()
        assert "Uploaded 1 reference:" in captured.out
        assert "ref1.png" in captured.out
        assert "Upload failed (1 item):" in captured.err
        assert "bad.png" in captured.err
        assert "Updated reference:" in captured.out
        assert "login_ui.png" in captured.out
        assert "Deleted 1 reference:" in captured.out
        assert str(storage.storage_dir / "login_ui.png") in captured.out
    finally:
        client.close()
