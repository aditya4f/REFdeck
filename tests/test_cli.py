"""Tests for CLI options, port binding, browser fallback, clipboard, and shutdown."""

from __future__ import annotations

import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import time
from urllib.parse import parse_qs, urlsplit
import urllib.request

import pytest

from refdeck import __version__
from refdeck import cli
from refdeck.clipboard import copy_text
from refdeck.config import RefdeckConfig
from refdeck.security import TOKEN_HEADER_NAME, generate_session_token
from refdeck.server import create_server
from refdeck.storage import StorageManager
from tests.conftest import encode_multipart, make_image_bytes, make_test_client


def test_cli_version_and_help() -> None:
    ver_res = subprocess.run(
        [sys.executable, "-m", "refdeck.cli", "--version"],
        capture_output=True,
        text=True,
        timeout=10.0,
        check=False,
    )
    assert ver_res.returncode == 0
    assert f"REFdeck v{__version__}" in ver_res.stdout

    help_res = subprocess.run(
        [sys.executable, "-m", "refdeck.cli", "--help"],
        capture_output=True,
        text=True,
        timeout=10.0,
        check=False,
    )
    assert help_res.returncode == 0
    assert "--port" in help_res.stdout
    assert "--no-browser" in help_res.stdout
    assert "--directory" in help_res.stdout


def test_cli_handles_occupied_port(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    busy_port = blocker.getsockname()[1]

    try:
        rc = cli.run_cli(
            ["--directory", str(tmp_path), "--port", str(busy_port), "--no-browser"]
        )
        captured = capsys.readouterr()
        assert rc == 1
        assert str(busy_port) in captured.err
        assert "already in use" in captured.err.lower()
    finally:
        blocker.close()


def test_cli_detects_cwd_and_respects_no_browser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    opened_urls: list[str] = []
    monkeypatch.setattr(cli, "open_browser_url", lambda url: opened_urls.append(url) or True)

    captured_servers: list[object] = []

    def fake_serve(server) -> None:
        captured_servers.append(server)
        server.server_close()

    monkeypatch.setattr(cli, "serve_until_interrupted", fake_serve)

    rc = cli.run_cli(["--no-browser"])
    out = capsys.readouterr().out
    assert rc == 0
    assert opened_urls == []
    assert "Project" in out
    assert str(tmp_path.resolve()) in out
    assert (tmp_path / "refds").is_dir()
    assert (tmp_path / ".gitignore").read_text(encoding="utf-8") == "refds/\n"
    assert "http://127.0.0.1:" in out
    assert "running" in out
    assert "Press Ctrl+C to stop." in out
    assert "REFdeck stopped." in out
    assert captured_servers and captured_servers[0].config.host == "127.0.0.1"


def test_cli_browser_failure_falls_back_gracefully(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setattr(cli, "open_browser_url", lambda _url: False)
    monkeypatch.setattr(cli, "serve_until_interrupted", lambda srv: srv.server_close())

    rc = cli.run_cli(["--directory", str(tmp_path)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "warn: could not open browser automatically" in out
    assert "open the Upload URL above" in out


def test_termux_browser_launch_handles_exit_codes_timeouts_and_real_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    for var in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY", "DISPLAY", "WAYLAND_DISPLAY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(
        "refdeck.cli.shutil.which",
        lambda cmd: "/data/data/com.termux/files/usr/bin/termux-open-url" if cmd == "termux-open-url" else None,
    )

    recorded_timeouts: list[float | None] = []

    # 1. Successful exit code 0 within timeout -> opened, no warning.
    def run_ok(cmd, timeout=None, **_kw):
        recorded_timeouts.append(timeout)
        return subprocess.CompletedProcess(cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("refdeck.cli.subprocess.run", run_ok)
    res_ok = cli.launch_browser("http://127.0.0.1:8765/?token=abc")
    assert res_ok.status == "opened"
    assert res_ok.ok is True
    assert recorded_timeouts[-1] is not None and recorded_timeouts[-1] >= 8.0

    # 2. Android AppOps post-dispatch NullPointerException returns rc=1 even when browser opens -> neutral, no false warning.
    appops_err = (
        "java.lang.reflect.InvocationTargetException\n"
        "Caused by: java.lang.NullPointerException\n"
        "\tat android.app.AppOpsManager.readAndLogNotedAppops(AppOpsManager.java:9751)\n"
        "\tat android.app.IActivityManager$Stub$Proxy.startActivityAsUser(IActivityManager.java:7248)\n"
    )
    monkeypatch.setattr(
        "refdeck.cli.subprocess.run",
        lambda cmd, **_kw: subprocess.CompletedProcess(cmd, returncode=1, stdout="", stderr=appops_err),
    )
    res_appops = cli.launch_browser("http://127.0.0.1:8765/?token=abc")
    assert res_appops.status == "unverified"
    assert res_appops.ok is True
    assert cli.open_browser_url("http://127.0.0.1:8765/?token=abc") is True

    monkeypatch.setattr(cli, "serve_until_interrupted", lambda srv: srv.server_close())
    rc_srv = cli.run_cli(["--directory", str(tmp_path)])
    out_srv = capsys.readouterr().out
    assert rc_srv == 0
    assert "warn:" not in out_srv
    assert "info: browser launch requested" in out_srv
    assert "Upload URL:" in out_srv

    # 3. Timeout waiting for `am` -> unverified neutral status, no false warning.
    def run_timeout(cmd, timeout=None, **_kw):
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout or 10.0)

    monkeypatch.setattr("refdeck.cli.subprocess.run", run_timeout)
    res_to = cli.launch_browser("http://127.0.0.1:8765/?token=abc")
    assert res_to.status == "unverified"
    assert res_to.ok is True

    # 4. Warning when activity already running / brought to front -> opened.
    monkeypatch.setattr(
        "refdeck.cli.subprocess.run",
        lambda cmd, **_kw: subprocess.CompletedProcess(
            cmd,
            returncode=1,
            stdout="Warning: Activity not started, its current task has been brought to the front\n",
            stderr="",
        ),
    )
    assert cli.launch_browser("http://127.0.0.1:8765/?token=abc").status == "opened"

    # 5. Genuine Intent resolution / permission failure -> failed + warning + manual fallback.
    monkeypatch.setattr(
        "refdeck.cli.subprocess.run",
        lambda cmd, **_kw: subprocess.CompletedProcess(
            cmd,
            returncode=1,
            stdout="",
            stderr="Error: Activity not started, unable to resolve Intent { act=android.intent.action.VIEW }\n",
        ),
    )
    res_fail = cli.launch_browser("http://127.0.0.1:8765/?token=abc")
    assert res_fail.status == "failed"
    assert res_fail.ok is False
    assert cli.open_browser_url("http://127.0.0.1:8765/?token=abc") is False

    rc_fail = cli.run_cli(["--directory", str(tmp_path), "--force"])
    out_fail = capsys.readouterr().out
    assert rc_fail == 0
    assert "warn: could not open browser automatically" in out_fail
    assert "open the Upload URL above" in out_fail

    # 6. Fallback to `termux-open` when `termux-open-url` is unavailable.
    monkeypatch.setattr(
        "refdeck.cli.shutil.which",
        lambda cmd: "/data/data/com.termux/files/usr/bin/termux-open" if cmd == "termux-open" else None,
    )
    monkeypatch.setattr(
        "refdeck.cli.subprocess.run",
        lambda cmd, **_kw: subprocess.CompletedProcess(cmd, returncode=0, stdout="", stderr=""),
    )
    res_open_fb = cli.launch_browser("http://127.0.0.1:8765/?token=abc")
    assert res_open_fb.status == "unverified"
    assert res_open_fb.ok is True

    # 7. Non-Termux desktop platform preserves webbrowser.open success/failure behavior.
    monkeypatch.setattr("refdeck.cli.shutil.which", lambda _cmd: None)
    monkeypatch.setattr("refdeck.cli.sys.platform", "linux")
    monkeypatch.setattr("refdeck.cli.platform.system", lambda: "Linux")
    for var in ("TERMUX_VERSION", "PREFIX", "ANDROID_ROOT"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr("refdeck.cli.webbrowser.open", lambda _u, new=2: True)
    assert cli.launch_browser("http://127.0.0.1:8765/?token=abc").status == "opened"
    monkeypatch.setattr("refdeck.cli.webbrowser.open", lambda _u, new=2: False)
    assert cli.launch_browser("http://127.0.0.1:8765/?token=abc").status == "failed"

    # 8. `refdeck open` maps opened / unverified / failed cleanly.
    fake_session = type(
        "FakeSession",
        (),
        {"host": "127.0.0.1", "port": 8765, "url": "http://127.0.0.1:8765/?token=abc"},
    )()
    monkeypatch.setattr(cli, "get_active_session", lambda *_a, **_kw: fake_session)
    monkeypatch.setattr(cli, "launch_browser", lambda _u: cli.BrowserLaunchResult("unverified", "rc=1"))
    assert cli.run_open(["--directory", str(tmp_path)]) == 0
    open_unv = capsys.readouterr().out
    assert "info: browser launch requested" in open_unv
    assert "warn:" not in open_unv

    monkeypatch.setattr(cli, "launch_browser", lambda _u: cli.BrowserLaunchResult("failed", "unable to resolve"))
    assert cli.run_open(["--directory", str(tmp_path)]) == 0
    open_fail = capsys.readouterr().out
    assert "warn: could not open browser automatically" in open_fail
    assert "unable to resolve" in open_fail


def test_live_stdlib_server_localhost_upload_and_clean_shutdown(tmp_path: Path) -> None:
    notifications: list[str] = []
    token = generate_session_token()
    client, config, storage = make_test_client(
        tmp_path,
        token=token,
        on_upload=lambda refs: notifications.append(cli.format_upload_notification(refs)),
    )
    try:
        home = client.get("/")
        assert home.status_code == 200

        resp = client.post(
            "/api/upload",
            headers={TOKEN_HEADER_NAME: config.token},
            files=[("files", ("IMG_001.png", make_image_bytes("PNG"), "image/png"))],
        )
        assert resp.status_code == 200
        saved_path = Path(resp.json()["uploaded"][0]["path"])
        assert saved_path.is_file()
        assert saved_path.parent == storage.storage_dir
        assert notifications and str(saved_path) in notifications[0]
    finally:
        client.close()


def test_clipboard_termux_and_failure_safety(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], str | None]] = []

    def fake_which(cmd: str) -> str | None:
        return (
            "/data/data/com.termux/files/usr/bin/termux-clipboard-set"
            if cmd == "termux-clipboard-set"
            else None
        )

    def fake_run(cmd, input=None, **_kwargs):
        calls.append((cmd, input))
        return subprocess.CompletedProcess(cmd, returncode=0, stderr="")

    monkeypatch.setattr("refdeck.clipboard.shutil.which", fake_which)
    monkeypatch.setattr("refdeck.clipboard.subprocess.run", fake_run)

    res = copy_text("/data/data/com.termux/files/home/proj/refds/ref1.png")
    assert res.success is True
    assert res.backend == "termux-clipboard-set"
    assert calls == [
        (
            ["/data/data/com.termux/files/usr/bin/termux-clipboard-set"],
            "/data/data/com.termux/files/home/proj/refds/ref1.png",
        )
    ]

    def timeout_run(*_args, **_kwargs):
        raise subprocess.TimeoutExpired(cmd="termux-clipboard-set", timeout=1.5)

    monkeypatch.setattr("refdeck.clipboard.subprocess.run", timeout_run)
    res_fail = copy_text("/tmp/ref1.png")
    assert res_fail.success is False
    assert res_fail.error is not None

    monkeypatch.setattr("refdeck.clipboard.shutil.which", lambda _cmd: None)
    assert copy_text("/tmp/ref1.png").success is False


def test_clipboard_linux_macos_windows_and_ssh_browser_skip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("refdeck.clipboard.platform.system", lambda: "Darwin")
    monkeypatch.setattr(
        "refdeck.clipboard.shutil.which",
        lambda cmd: "/usr/bin/pbcopy" if cmd == "pbcopy" else None,
    )
    monkeypatch.setattr(
        "refdeck.clipboard.subprocess.run",
        lambda cmd, **_kw: subprocess.CompletedProcess(cmd, returncode=0, stderr=""),
    )
    assert copy_text("/tmp/ref1.png").backend == "pbcopy"

    monkeypatch.setattr("refdeck.clipboard.platform.system", lambda: "Linux")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.setattr(
        "refdeck.clipboard.shutil.which",
        lambda cmd: "/usr/bin/wl-copy" if cmd == "wl-copy" else None,
    )
    assert copy_text("/tmp/ref1.png").backend == "wl-copy"

    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(
        "refdeck.clipboard.shutil.which",
        lambda cmd: "/usr/bin/xclip" if cmd == "xclip" else None,
    )
    assert copy_text("/tmp/ref1.png").backend == "xclip"

    monkeypatch.setenv("SSH_CONNECTION", "10.0.0.1 51234 10.0.0.2 22")
    assert cli.open_browser_url("http://127.0.0.1:8765/?token=abc") is False


def test_cli_subprocess_e2e_upload_and_sigint_shutdown(tmp_path: Path) -> None:
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "refdeck.cli",
            "--directory",
            str(tmp_path),
            "--no-browser",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
    )
    assert proc.stdout is not None
    collected: list[str] = []
    upload_url = ""
    try:
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            line = proc.stdout.readline()
            if not line:
                if proc.poll() is not None:
                    break
                continue
            collected.append(line)
            m = re.search(r"(http://127\.0\.0\.1:\d+/\?token=\S+)", line)
            if m:
                upload_url = m.group(1)
            if "Press Ctrl+C to stop." in line:
                break

        assert upload_url, f"Missing Upload URL in output: {''.join(collected)}"
        parsed = urlsplit(upload_url)
        token = parse_qs(parsed.query)["token"][0]
        base = f"{parsed.scheme}://{parsed.netloc}"

        body, content_type = encode_multipart(
            [("files", ("IMG_e2e.png", make_image_bytes("PNG"), "image/png"))]
        )
        req = urllib.request.Request(
            f"{base}/api/upload",
            data=body,
            headers={
                TOKEN_HEADER_NAME: token,
                "Content-Type": content_type,
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            assert resp.status == 200

        expected_path = tmp_path.resolve() / "refds" / "ref1.png"
        assert expected_path.is_file()

        proc.send_signal(signal.SIGINT)
        remaining_out, _ = proc.communicate(timeout=5.0)
        full_out = "".join(collected) + remaining_out
        assert str(expected_path) in full_out
        assert "REFdeck stopped." in full_out
        assert proc.returncode == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3.0)
