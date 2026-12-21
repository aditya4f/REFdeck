"""Tests for centralized commands.toml configuration, validation, and shims."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

import pytest

from refdeck.commands_config import (
    DEFAULT_COMMANDS,
    CommandConfigError,
    _fallback_parse_toml,
    configured_command_name,
    install_command_shims,
    load_commands_config,
    parse_toml_text,
)
from refdeck.commands_config import main as commands_config_main
from refdeck.extra_cli import run_rdconfig
from refdeck.security import generate_session_token
from tests.conftest import make_test_client


def test_default_commands_config_loads_cleanly() -> None:
    cfg = load_commands_config()
    assert cfg.get_command("serve") == "refdeck"
    assert cfg.get_command("rename") == "rdrename"
    assert cfg.get_command("list") == "rdlist"
    assert cfg.get_command("clean") == "rdclean"
    assert cfg.get_command("config") == "rdconfig"
    assert cfg.get_command("clip") == "rdclip"


def test_custom_commands_toml_and_py310_fallback_parser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    custom_toml = tmp_path / "commands.toml"
    toml_body = """
# User-customized commands
[commands]
serve = "rdup"
rename = "rdmode"
list = "rdls"

[aliases]
serve = ["refstart", "rd"]
list = ["refs"]
"""
    custom_toml.write_text(toml_body, encoding="utf-8")
    monkeypatch.setenv("REFDECK_COMMANDS_FILE", str(custom_toml))

    cfg = load_commands_config()
    assert cfg.get_command("serve") == "rdup"
    assert cfg.get_command("rename") == "rdmode"
    assert cfg.get_command("list") == "rdls"
    assert cfg.aliases["serve"] == ["refstart", "rd"]
    assert cfg.resolve_action("refstart") == "serve"
    assert cfg.resolve_action("rdup") == "serve"

    # Python 3.10 fallback parser produces equivalent output.
    assert _fallback_parse_toml(toml_body) == parse_toml_text(toml_body)


@pytest.mark.parametrize(
    "bad_toml",
    [
        '[other]\nfoo = "bar"\n',
        '[commands]\nunknown_action = "foo"\n',
        '[commands]\nserve = "bad space"\n',
        '[commands]\nserve = "dir/cmd"\n',
        '[commands]\nserve = "cmd.bat"\n',
        '[commands]\nserve = "con"\n',
        '[commands]\nserve = "rdinit"\n',
        '[commands]\nserve = "same"\nrename = "same"\n',
        '[commands]\nserve = "rdup"\n[aliases]\nlist = ["RDUP"]\n',
        '[aliases]\nserve = "not-a-list"\n',
    ],
)
def test_invalid_commands_toml_rejected(
    tmp_path: Path, bad_toml: str
) -> None:
    cfg_path = tmp_path / "bad_commands.toml"
    cfg_path.write_text(bad_toml, encoding="utf-8")
    with pytest.raises(CommandConfigError):
        load_commands_config(cfg_path)


def test_install_command_shims_posix_and_windows_and_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    custom_toml = tmp_path / "commands.toml"
    custom_toml.write_text(
        '[commands]\nserve = "rdup"\n[aliases]\nserve = ["up"]\n',
        encoding="utf-8",
    )
    cfg = load_commands_config(custom_toml)
    bin_dir = tmp_path / "bin"

    installed_dir, written = install_command_shims(bin_dir, cfg)
    assert installed_dir == bin_dir.resolve()
    names = {p.name for p in written}
    assert {"rdup", "up", "rdrename", "rdlist", "rdclean", "rdconfig", "rdclip"} <= names
    assert (bin_dir / "rdup").exists()

    # Executing generated wrapper runs the underlying CLI (--version).
    proc = subprocess.run(
        [str(bin_dir / "rdup"), "--version"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "REFdeck v" in proc.stdout

    # Changing command name cleans up stale wrapper via manifest.
    custom_toml.write_text('[commands]\nserve = "rdgo"\n[aliases]\nserve = []\n', encoding="utf-8")
    cfg2 = load_commands_config(custom_toml)
    install_command_shims(bin_dir, cfg2)
    assert (bin_dir / "rdgo").exists()
    assert not (bin_dir / "rdup").exists()
    assert not (bin_dir / "up").exists()

    # Simulate Windows wrapper generation (.cmd).
    win_bin = tmp_path / "win_bin"
    monkeypatch.setattr(os, "name", "nt")
    _, win_written = install_command_shims(win_bin, cfg2, python_exe="C:\\Python312\\python.exe")
    cmd_names = {p.name for p in win_written}
    assert "rdgo.cmd" in cmd_names
    cmd_text = (win_bin / "rdgo.cmd").read_text(encoding="utf-8")
    assert "@echo off" in cmd_text
    assert "refdeck.cli" in cmd_text


def test_rdconfig_commands_cli_and_shell_snippets(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_rdconfig(["commands", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["commands"]["serve"] == "refdeck"

    for shell_name, expected in (
        ("bash", "alias refdeck="),
        ("zsh", "alias rdrename="),
        ("termux", "alias rdlist="),
        ("powershell", "function refdeck {"),
        ("cmd", "doskey refdeck="),
    ):
        assert run_rdconfig(["commands", "--shell", shell_name]) == 0
        out = capsys.readouterr().out
        assert expected in out

    win_or_posix_bin = tmp_path / "shims"
    assert run_rdconfig(["commands", "--install", "--bin-dir", str(win_or_posix_bin)]) == 0
    install_out = capsys.readouterr().out
    assert "installed" in install_out.lower()
    assert "command(s)" in install_out


def test_session_endpoint_exposes_configured_commands_and_simplified_ui(
    tmp_path: Path,
) -> None:
    token = generate_session_token()
    client, _, _ = make_test_client(tmp_path, token=token)
    try:
        sess = client.get("/api/session", headers={"X-REFdeck-Token": token})
        assert sess.status_code == 200
        commands = sess.json()["commands"]
        assert any(c["command"] == "refdeck" for c in commands)

        html = client.get("/").text
        assert 'id="tab-uploads"' in html
        assert 'id="tab-settings"' in html
        assert "bottom-nav" not in html

        app_js = client.get("/static/app.js").text
        assert "/api/references/rename" in app_js
        assert "renameReference" in app_js
    finally:
        client.close()


def test_configured_command_name_falls_back_to_default_when_config_is_invalid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    custom_toml = tmp_path / "commands.toml"
    custom_toml.write_text('[commands]\nlist = "rdls"\n', encoding="utf-8")
    monkeypatch.setenv("REFDECK_COMMANDS_FILE", str(custom_toml))
    assert configured_command_name("list") == "rdls"
    assert configured_command_name("serve") == "refdeck"

    monkeypatch.setenv("REFDECK_COMMANDS_FILE", str(tmp_path / "missing.toml"))
    for action, default in DEFAULT_COMMANDS.items():
        assert configured_command_name(action) == default


def test_unreadable_repo_commands_toml_raises_config_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _UnreadableToml:
        def is_file(self) -> bool:
            return True

        def read_text(self, encoding: str | None = None) -> str:
            raise PermissionError("permission denied")

        def __str__(self) -> str:
            return "/repo/commands.toml"

    monkeypatch.delenv("REFDECK_COMMANDS_FILE", raising=False)
    monkeypatch.setattr(
        "refdeck.commands_config.get_repo_commands_path", lambda: _UnreadableToml()
    )
    with pytest.raises(CommandConfigError, match="Cannot read /repo/commands.toml"):
        load_commands_config()
    # Help text still renders with the built-in names.
    assert configured_command_name("clip") == "rdclip"


def test_commands_config_main_reports_errors_without_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A bin dir path that is an existing file makes mkdir fail with an OSError.
    not_a_dir = tmp_path / "bin"
    not_a_dir.write_text("occupied", encoding="utf-8")
    assert commands_config_main(["install", str(not_a_dir)]) == 1
    assert capsys.readouterr().err.startswith("error: ")

    monkeypatch.setenv("REFDECK_COMMANDS_FILE", str(tmp_path / "missing.toml"))
    assert commands_config_main([]) == 1
    assert "REFDECK_COMMANDS_FILE points to missing file" in capsys.readouterr().err
