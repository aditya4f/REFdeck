"""Smoke-test an *installed* REFdeck distribution (wheel or sdist).

Run with the Python interpreter of the environment REFdeck was installed into,
from a directory outside the source checkout, ideally with ``-I``::

    <venv-python> -I .github/scripts/smoke_installed.py

It verifies that the package is imported from site-packages (not the repo),
that every console script and ``python -m refdeck`` work, that bundled web
assets ship in the distribution, and that a real upload server accepts an
image upload end to end. Everything is written into a throwaway temp
directory: user settings and real projects are never touched.
"""

from __future__ import annotations

import importlib.metadata
import importlib.resources
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
import urllib.request
import uuid
import zlib
from typing import NoReturn

COMMANDS = ("refdeck", "rdrename", "rdlist", "rdclean", "rdconfig", "rdclip")
WEB_ASSETS = ("index.html", "app.js", "style.css", "theme.js")
TOKEN_RE = re.compile(r"\?token=([A-Za-z0-9_\-]+)")
PORT_RE = re.compile(r"http://127\.0\.0\.1:(\d+)")


def fail(msg: str) -> NoReturn:
    print(f"FAIL: {msg}", file=sys.stderr)
    sys.exit(1)


def ok(msg: str) -> None:
    print(f"ok: {msg}")


def find_script(name: str) -> str:
    scripts_dir = Path(sysconfig.get_path("scripts"))
    for candidate in (scripts_dir / name, scripts_dir / f"{name}.exe"):
        if candidate.is_file():
            return str(candidate)
    found = shutil.which(name)
    if not found:
        fail(f"console script {name!r} not installed (looked in {scripts_dir})")
    return found  # type: ignore[return-value]


def run(cmd: list[str], env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd, env=env, cwd=cwd, capture_output=True, text=True, timeout=120, encoding="utf-8"
    )


def make_png() -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    ihdr = struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0)
    raw = b"".join(b"\x00" + b"\xff\x00\x00" * 2 for _ in range(2))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def main() -> int:
    import refdeck

    pkg_file = Path(refdeck.__file__).resolve()
    if "site-packages" not in pkg_file.parts and "dist-packages" not in pkg_file.parts:
        fail(f"refdeck imported from {pkg_file}, not from an installed distribution")
    ok(f"imported from {pkg_file.parent}")

    dist_version = importlib.metadata.version("refdeck")
    if dist_version != refdeck.__version__:
        fail(f"metadata version {dist_version} != refdeck.__version__ {refdeck.__version__}")
    ok(f"version {dist_version}")

    for asset in WEB_ASSETS:
        data = importlib.resources.files("refdeck").joinpath("web", asset).read_bytes()
        if not data:
            fail(f"web asset {asset} is empty")
    ok("bundled web assets present")

    work = Path(tempfile.mkdtemp(prefix="refdeck-smoke-"))
    project = work / "project"
    project.mkdir()
    env = dict(os.environ)
    env.update(
        {
            "REFDECK_CONFIG_DIR": str(work / "config"),
            "NO_COLOR": "1",
            "PYTHONIOENCODING": "utf-8",
            "BROWSER": "",
        }
    )
    env.pop("REFDECK_COMMANDS_FILE", None)

    try:
        refdeck_cmd = find_script("refdeck")
        res = run([refdeck_cmd, "--version"], env, work)
        if res.returncode != 0 or dist_version not in res.stdout:
            fail(f"refdeck --version: rc={res.returncode} out={res.stdout!r} err={res.stderr!r}")
        ok(f"refdeck --version -> {res.stdout.strip()}")

        res = run([sys.executable, "-m", "refdeck", "--version"], env, work)
        if res.returncode != 0 or dist_version not in res.stdout:
            fail(f"python -m refdeck --version: rc={res.returncode} err={res.stderr!r}")
        ok("python -m refdeck --version")

        for name in COMMANDS:
            res = run([find_script(name), "--help"], env, work)
            if res.returncode != 0 or "usage" not in res.stdout.lower():
                fail(f"{name} --help: rc={res.returncode} err={res.stderr!r}")
        ok("all console scripts respond to --help")

        for sub in (["version"], ["doctor", "--json", "--directory", str(project)]):
            res = run([refdeck_cmd, *sub], env, work)
            if res.returncode != 0:
                fail(f"refdeck {' '.join(sub)}: rc={res.returncode} err={res.stderr!r}")
        doctor = json.loads(res.stdout)
        cmd_check = next(c for c in doctor["checks"] if c["name"] == "commands")
        if cmd_check["status"] != "ok":
            fail(f"doctor commands check: {cmd_check}")
        ok("refdeck version / doctor --json")

        # End-to-end: start the real server, upload an image, list it.
        proc = subprocess.Popen(
            [refdeck_cmd, "--no-browser", "--directory", str(project)],
            env=env,
            cwd=work,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
        )
        output: list[str] = []
        reader = threading.Thread(
            target=lambda: [output.append(line) for line in proc.stdout],  # type: ignore[union-attr]
            daemon=True,
        )
        reader.start()
        try:
            token: str | None = None
            port: str | None = None
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline and not (token and port):
                text = "".join(output)
                t, p = TOKEN_RE.search(text), PORT_RE.search(text)
                token, port = (t.group(1) if t else None), (p.group(1) if p else None)
                if proc.poll() is not None:
                    break
                time.sleep(0.2)
            if not (token and port):
                fail(f"server did not report an upload URL:\n{''.join(output)}")
            assert token is not None and port is not None
            ok(f"server listening on 127.0.0.1:{port}")

            boundary = uuid.uuid4().hex
            png = make_png()
            body = (
                f"--{boundary}\r\n"
                'Content-Disposition: form-data; name="files"; filename="smoke.png"\r\n'
                "Content-Type: image/png\r\n\r\n"
            ).encode() + png + f"\r\n--{boundary}--\r\n".encode()
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/upload",
                data=body,
                method="POST",
                headers={
                    "Content-Type": f"multipart/form-data; boundary={boundary}",
                    "X-REFdeck-Token": token,
                },
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                result = json.loads(resp.read())
            if result.get("errors") or len(result.get("uploaded", [])) != 1:
                fail(f"upload response: {result}")
            saved = result["uploaded"][0]["name"]
            stored = project / "refds" / saved
            if not stored.is_file() or stored.read_bytes() != png:
                fail(f"uploaded file not stored correctly at {stored}")
            ok(f"uploaded image stored as refds/{saved}")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()

        res = run([find_script("rdlist"), "--json", "--directory", str(project)], env, work)
        if res.returncode != 0 or saved not in res.stdout:
            fail(f"rdlist --json: rc={res.returncode} out={res.stdout!r} err={res.stderr!r}")
        ok("rdlist reports the uploaded reference")
    finally:
        shutil.rmtree(work, ignore_errors=True)

    print("SMOKE TEST PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
