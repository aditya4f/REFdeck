"""Tests for the self-locating rdinit bootstrap and launcher script."""

from __future__ import annotations

import os
from pathlib import Path
import re
import signal
import subprocess
import time
from urllib.parse import parse_qs, urlsplit
import urllib.request

import pytest

from refdeck import __version__
from refdeck.security import TOKEN_HEADER_NAME
from tests.conftest import encode_multipart, make_image_bytes

REPO_ROOT = Path(__file__).resolve().parent.parent
RDINIT_PATH = REPO_ROOT / "rdinit"


@pytest.fixture(scope="module", autouse=True)
def _bootstrap_repo_rdinit_env(tmp_path_factory: pytest.TempPathFactory) -> None:
    """Bootstrap rdinit's default <repo>/.venv once before the tests run.

    In a fresh clone the first rdinit call creates the venv and pip-installs
    REFdeck, which can take minutes, while the tests below give rdinit only a
    few seconds per call. Doing it once here (idempotent and quick when the
    venv is already current) keeps those timeouts measuring rdinit itself.
    """
    env = os.environ.copy()
    env["RDINIT_BIN_DIR"] = str(tmp_path_factory.mktemp("rdinit-bootstrap-bin"))
    env["RDINIT_SKIP_RC"] = "1"
    res = subprocess.run(
        [str(RDINIT_PATH), "--install-only"],
        cwd=tmp_path_factory.mktemp("rdinit-bootstrap-cwd"),
        env=env,
        capture_output=True,
        text=True,
        timeout=600.0,
        check=False,
    )
    assert res.returncode == 0, f"rdinit bootstrap failed:\n{res.stdout}\n{res.stderr}"


def test_rdinit_help_and_version_from_another_dir(tmp_path: Path) -> None:
    env = os.environ.copy()
    env["RDINIT_BIN_DIR"] = str(tmp_path / "bin")
    env["RDINIT_SKIP_RC"] = "1"

    help_proc = subprocess.run(
        [str(RDINIT_PATH), "--help"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=10.0,
        check=False,
    )
    assert help_proc.returncode == 0
    assert "Usage: rdinit" in help_proc.stdout
    assert "--install-only" in help_proc.stdout

    ver_proc = subprocess.run(
        [str(RDINIT_PATH), "-V"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=15.0,
        check=False,
    )
    assert ver_proc.returncode == 0
    assert f"REFdeck v{__version__}" in ver_proc.stdout


def test_rdinit_fresh_venv_and_symlink_self_discovery(tmp_path: Path) -> None:
    venv_dir = tmp_path / "custom_venv"
    bin_dir = tmp_path / "custom_bin"
    env = os.environ.copy()
    env["RDINIT_VENV_DIR"] = str(venv_dir)
    env["RDINIT_BIN_DIR"] = str(bin_dir)
    env["RDINIT_SKIP_RC"] = "1"

    # Run from an unrelated directory to prove self-location of REPO_ROOT.
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    res = subprocess.run(
        [str(RDINIT_PATH), "--install-only"],
        cwd=work_dir,
        env=env,
        capture_output=True,
        text=True,
        timeout=60.0,
        check=False,
    )
    assert res.returncode == 0, res.stderr + res.stdout
    assert (venv_dir / "bin" / "refdeck").is_file()
    assert (venv_dir / "bin" / "rdrename").is_file()
    assert (venv_dir / "bin" / "rdlist").is_file()
    assert (venv_dir / "bin" / "rdclean").is_file()
    assert (venv_dir / "bin" / "rdconfig").is_file()
    assert (venv_dir / "bin" / "rdclip").is_file()
    assert (venv_dir / ".rdinit_stamp").is_file()
    assert (bin_dir / "rdinit").exists()
    assert (bin_dir / "refdeck").exists()
    assert (bin_dir / "rdrename").exists()
    assert (bin_dir / "rdlist").exists()
    assert (bin_dir / "rdclean").exists()
    assert (bin_dir / "rdconfig").exists()
    assert (bin_dir / "rdclip").exists()

    # Invoking the symlinked rdinit from another folder still discovers REPO_ROOT.
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    symlink_res = subprocess.run(
        [str(bin_dir / "rdinit"), "-V"],
        cwd=other_dir,
        env=env,
        capture_output=True,
        text=True,
        timeout=15.0,
        check=False,
    )
    assert symlink_res.returncode == 0
    assert f"REFdeck v{__version__}" in symlink_res.stdout


def test_rdinit_recovers_from_broken_foreign_venv(tmp_path: Path) -> None:
    venv_dir = tmp_path / "broken_venv"
    (venv_dir / "bin").mkdir(parents=True)
    # Simulate a dangling python3 symlink from another environment (e.g. PRoot vs Termux).
    (venv_dir / "bin" / "python3").symlink_to("/nonexistent/foreign/python3")
    (venv_dir / "bin" / "python").symlink_to("python3")

    bin_dir = tmp_path / "bin"
    env = os.environ.copy()
    env["RDINIT_VENV_DIR"] = str(venv_dir)
    env["RDINIT_BIN_DIR"] = str(bin_dir)
    env["RDINIT_SKIP_RC"] = "1"

    res = subprocess.run(
        [str(RDINIT_PATH), "--install-only"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60.0,
        check=False,
    )
    assert res.returncode == 0, res.stderr + res.stdout
    assert "Removing broken virtual environment" in res.stdout
    assert (venv_dir / "bin" / "python").exists()
    assert (bin_dir / "refdeck").exists()


def test_rdinit_direct_mode_runs_without_venv(tmp_path: Path) -> None:
    venv_dir = tmp_path / "should_not_exist_venv"
    bin_dir = tmp_path / "bin"
    cfg_dir = tmp_path / "cfg"
    env = os.environ.copy()
    env["RDINIT_VENV_DIR"] = str(venv_dir)
    env["RDINIT_BIN_DIR"] = str(bin_dir)
    env["RDINIT_SKIP_RC"] = "1"
    env["REFDECK_CONFIG_DIR"] = str(cfg_dir)

    res = subprocess.run(
        [str(RDINIT_PATH), "--direct", "--install-only"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60.0,
        check=False,
    )
    assert res.returncode == 0, res.stderr + res.stdout
    assert not venv_dir.exists()
    assert (bin_dir / "refdeck").is_file()
    assert (bin_dir / "rdrename").is_file()
    assert (bin_dir / "rdlist").is_file()
    assert (bin_dir / "rdclean").is_file()
    assert (bin_dir / "rdconfig").is_file()
    assert (bin_dir / "rdclip").is_file()

    ver_res = subprocess.run(
        [str(bin_dir / "refdeck"), "-V"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=15.0,
        check=False,
    )
    assert ver_res.returncode == 0
    assert f"REFdeck v{__version__}" in ver_res.stdout

    list_res = subprocess.run(
        [str(bin_dir / "rdlist"), "--directory", str(tmp_path)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=15.0,
        check=False,
    )
    assert list_res.returncode == 0
    assert "No references found" in list_res.stdout

    rename_res = subprocess.run(
        [str(bin_dir / "rdrename"), "OFF"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=15.0,
        check=False,
    )
    assert rename_res.returncode == 0
    assert "OFF" in rename_res.stdout


def test_rdinit_falls_back_to_direct_when_venv_creation_fails(tmp_path: Path) -> None:
    import sys

    fake_bin = tmp_path / "fake_bin"
    fake_bin.mkdir()
    fake_py = fake_bin / "python3"
    fake_py.write_text(
        f"""#!/usr/bin/env sh
for arg in "$@"; do
    if [ "$arg" = "venv" ]; then
        echo "Simulated venv failure" >&2
        exit 1
    fi
done
exec "{sys.executable}" "$@"
""",
        encoding="utf-8",
    )
    fake_py.chmod(0o755)

    venv_dir = tmp_path / "uncreatable_venv"
    bin_dir = tmp_path / "out_bin"
    env = os.environ.copy()
    env["PATH"] = f"{fake_bin}:{env['PATH']}"
    env["RDINIT_VENV_DIR"] = str(venv_dir)
    env["RDINIT_BIN_DIR"] = str(bin_dir)
    env["RDINIT_SKIP_RC"] = "1"

    res = subprocess.run(
        [str(RDINIT_PATH), "--install-only"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60.0,
        check=False,
    )
    assert res.returncode == 0, res.stderr + res.stdout
    assert "switching to direct Python mode" in res.stdout
    assert not venv_dir.exists()
    assert (bin_dir / "refdeck").is_file()
    assert (bin_dir / "rdrename").is_file()
    assert (bin_dir / "rdlist").is_file()
    assert (bin_dir / "rdclean").is_file()
    assert (bin_dir / "rdconfig").is_file()
    assert (bin_dir / "rdclip").is_file()

    ver_res = subprocess.run(
        [str(bin_dir / "refdeck"), "-V"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=15.0,
        check=False,
    )
    assert ver_res.returncode == 0
    assert f"REFdeck v{__version__}" in ver_res.stdout

    list_res = subprocess.run(
        [str(bin_dir / "rdlist"), "--directory", str(tmp_path)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=15.0,
        check=False,
    )
    assert list_res.returncode == 0
    assert "No references found" in list_res.stdout


def test_rdinit_in_repo_dir_sets_up_and_exits_cleanly(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    env = os.environ.copy()
    env["RDINIT_BIN_DIR"] = str(bin_dir)
    env["RDINIT_SKIP_RC"] = "1"

    res = subprocess.run(
        [str(RDINIT_PATH)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=15.0,
        check=False,
    )
    assert res.returncode == 0
    assert "REFdeck is ready!" in res.stdout


def test_rdinit_launches_in_target_project_dir_and_handles_upload(
    tmp_path: Path,
) -> None:
    project_dir = tmp_path / "my project"
    project_dir.mkdir()
    bin_dir = tmp_path / "bin"

    env = os.environ.copy()
    env["RDINIT_BIN_DIR"] = str(bin_dir)
    env["RDINIT_SKIP_RC"] = "1"
    env["PYTHONUNBUFFERED"] = "1"

    proc = subprocess.Popen(
        [str(RDINIT_PATH), "--no-browser"],
        cwd=project_dir,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert proc.stdout is not None
    collected: list[str] = []
    upload_url = ""
    try:
        deadline = time.monotonic() + 10.0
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

        for _ in range(40):
            try:
                with urllib.request.urlopen(f"{base}/", timeout=0.5) as home_resp:
                    if home_resp.status == 200:
                        break
            except OSError:
                time.sleep(0.05)

        body, content_type = encode_multipart(
            [("files", ("shot.png", make_image_bytes("PNG"), "image/png"))]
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
        expected = project_dir.resolve() / "refds" / "ref1.png"
        assert expected.is_file()
        assert (project_dir / ".gitignore").read_text(encoding="utf-8") == "refds/\n"

        proc.send_signal(signal.SIGINT)
        remaining_out, _ = proc.communicate(timeout=5.0)
        full_out = "".join(collected) + remaining_out
        assert str(expected) in full_out
        assert "REFdeck stopped." in full_out
        assert proc.returncode == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3.0)
