"""Regression tests: uploaded references must be discoverable by coding-agent file search.

Coding agents build their "@" file autocomplete with ripgrep-style discovery
(Claude Code and opencode list files through ripgrep; Codex uses the same
`ignore` crate). That discovery honours `.gitignore`, so the `refds/` entry
REFdeck adds to keep references out of Git also hid them from "@" mentions.

These tests drive the real tools instead of re-reading REFdeck's own output:
`rg --files` stands in for agent discovery and `git` proves references still
never reach a commit. They are skipped only when a tool is not installed.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import time
from urllib.parse import parse_qs, urlsplit
import urllib.request

import pytest

from refdeck import cli
from refdeck.config import TEMP_FILE_PREFIX, save_user_settings
from refdeck.doctor import collect_diagnostics
from refdeck.security import TOKEN_HEADER_NAME, generate_session_token
from refdeck.storage import (
    agent_ignore_rules,
    ensure_agent_ignore,
    ensure_gitignore,
)
from tests.conftest import encode_multipart, make_image_bytes, make_test_client

RG = shutil.which("rg")
GIT = shutil.which("git")
needs_rg = pytest.mark.skipif(RG is None, reason="ripgrep (rg) is not installed")
needs_git = pytest.mark.skipif(GIT is None, reason="git is not installed")

AGENT_RULES = "!/refds/\n!/refds/**\n/refds/**/.refdeck_tmp_*\n"


def _git(project: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(
        [GIT or "git", "-C", str(project), *args],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        env=env,
    )


def _git_init(project: Path) -> None:
    assert _git(project, "init", "-q").returncode == 0


def _rg_files(project: Path) -> set[str]:
    """List files exactly as ripgrep-based "@" autocomplete discovers them."""
    proc = subprocess.run(
        [RG or "rg", "--files"],
        cwd=project,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode in (0, 1), proc.stderr  # 1 = no files found
    return {line.replace("\\", "/") for line in proc.stdout.splitlines() if line}


def _git_would_commit(project: Path) -> set[str]:
    proc = _git(project, "add", "--all", "--dry-run")
    assert proc.returncode == 0, proc.stderr
    return {m.group(1) for m in re.finditer(r"^add '(.+)'$", proc.stdout, re.M)}


def _populate_refs(project: Path, storage: str = "refds") -> None:
    (project / storage / "ui").mkdir(parents=True, exist_ok=True)
    (project / storage / "ref1.png").write_bytes(b"png")
    (project / storage / "ui" / "ref2.png").write_bytes(b"png")
    (project / storage / f"{TEMP_FILE_PREFIX}abc").write_bytes(b"partial")
    (project / storage / "ui" / f"{TEMP_FILE_PREFIX}def").write_bytes(b"partial")
    (project / "main.py").write_text("print('hi')\n", encoding="utf-8")


# --- The reported bug, reproduced with real discovery tools -------------------


@needs_rg
@needs_git
def test_gitignore_alone_hides_references_from_agent_file_search(tmp_path: Path) -> None:
    """Root cause: the `.gitignore` entry by itself hides refds/ from rg discovery."""
    _git_init(tmp_path)
    _populate_refs(tmp_path)
    ensure_gitignore(tmp_path)

    found = _rg_files(tmp_path)
    assert "main.py" in found
    assert not any(path.startswith("refds/") for path in found)


@needs_rg
@needs_git
def test_references_discoverable_by_agents_but_never_committed(tmp_path: Path) -> None:
    _git_init(tmp_path)
    _populate_refs(tmp_path)
    assert ensure_gitignore(tmp_path).status == "created"
    assert ensure_agent_ignore(tmp_path).status == "created"

    found = _rg_files(tmp_path)
    assert {"refds/ref1.png", "refds/ui/ref2.png", "main.py"} <= found
    # In-flight upload fragments stay out of "@" suggestions.
    assert not any(TEMP_FILE_PREFIX in path for path in found)

    # Git does not read .ignore: references are still ignored and never staged.
    staged = _git_would_commit(tmp_path)
    assert "main.py" in staged
    assert not any(path.startswith("refds/") for path in staged)
    assert _git(tmp_path, "check-ignore", "-q", "refds/ref1.png").returncode == 0
    assert _git(tmp_path, "check-ignore", "-q", "refds/ui/ref2.png").returncode == 0


@needs_rg
@needs_git
@pytest.mark.parametrize(
    "user_gitignore",
    ["*.png\n", "refds/*\n", "/refds/\n", "refds\n", "*.png\nrefds/**\n"],
)
def test_discovery_survives_broader_user_gitignore_patterns(
    tmp_path: Path, user_gitignore: str
) -> None:
    _git_init(tmp_path)
    _populate_refs(tmp_path)
    (tmp_path / ".gitignore").write_text(user_gitignore, encoding="utf-8")
    ensure_gitignore(tmp_path)
    ensure_agent_ignore(tmp_path)

    found = _rg_files(tmp_path)
    assert {"refds/ref1.png", "refds/ui/ref2.png"} <= found
    assert not any(path.startswith("refds/") for path in _git_would_commit(tmp_path))


@needs_rg
@needs_git
def test_rules_are_anchored_to_the_project_storage_folder(tmp_path: Path) -> None:
    """An unrelated nested folder named refds/ that the user ignores stays hidden."""
    _git_init(tmp_path)
    _populate_refs(tmp_path)
    (tmp_path / "vendor" / "refds").mkdir(parents=True)
    (tmp_path / "vendor" / "refds" / "x.png").write_bytes(b"png")
    (tmp_path / ".gitignore").write_text("vendor/\n", encoding="utf-8")
    ensure_gitignore(tmp_path)
    ensure_agent_ignore(tmp_path)

    found = _rg_files(tmp_path)
    assert "refds/ref1.png" in found
    assert "vendor/refds/x.png" not in found


@needs_rg
@needs_git
@pytest.mark.parametrize("storage", ["references", ".refs", "my.refs"])
def test_custom_storage_folder_is_discoverable(tmp_path: Path, storage: str) -> None:
    _git_init(tmp_path)
    _populate_refs(tmp_path, storage)
    ensure_gitignore(tmp_path, entry=f"{storage}/")
    ensure_agent_ignore(tmp_path, storage)

    found = _rg_files(tmp_path)
    assert {f"{storage}/ref1.png", f"{storage}/ui/ref2.png"} <= found
    assert not any(TEMP_FILE_PREFIX in path for path in found)
    assert not any(path.startswith(f"{storage}/") for path in _git_would_commit(tmp_path))


@needs_rg
def test_discoverable_outside_a_git_repository(tmp_path: Path) -> None:
    _populate_refs(tmp_path)
    ensure_gitignore(tmp_path)
    ensure_agent_ignore(tmp_path)
    found = _rg_files(tmp_path)
    assert {"refds/ref1.png", "refds/ui/ref2.png"} <= found
    assert not any(TEMP_FILE_PREFIX in path for path in found)


# --- .ignore file management ---------------------------------------------------


def test_creates_ignore_with_explanatory_header(tmp_path: Path) -> None:
    res = ensure_agent_ignore(tmp_path)
    assert res.status == "created"
    assert res.warning is None
    text = (tmp_path / ".ignore").read_text(encoding="utf-8")
    assert text.startswith("# REFdeck:")
    assert text.endswith(AGENT_RULES)
    assert agent_ignore_rules() == AGENT_RULES.splitlines()


def test_appends_to_existing_ignore_preserving_content_and_crlf(tmp_path: Path) -> None:
    ig = tmp_path / ".ignore"
    ig.write_bytes(b"node_modules/\r\n*.lock")
    assert ensure_agent_ignore(tmp_path).status == "updated"
    data = ig.read_bytes()
    assert data.startswith(b"node_modules/\r\n*.lock\r\n# REFdeck:")
    assert data.endswith(AGENT_RULES.replace("\n", "\r\n").encode())
    assert b"\n" not in data.replace(b"\r\n", b"")


def test_ensure_agent_ignore_is_idempotent(tmp_path: Path) -> None:
    ensure_agent_ignore(tmp_path)
    first = (tmp_path / ".ignore").read_bytes()
    assert ensure_agent_ignore(tmp_path).status == "already_present"
    assert (tmp_path / ".ignore").read_bytes() == first


def test_incomplete_or_misordered_rules_are_completed(tmp_path: Path) -> None:
    ig = tmp_path / ".ignore"
    # Temp rule before the whitelist would let temp fragments show up again.
    ig.write_text("/refds/**/.refdeck_tmp_*\n!/refds/\n!/refds/**\n", encoding="utf-8")
    assert ensure_agent_ignore(tmp_path).status == "updated"
    assert ig.read_text(encoding="utf-8").endswith(AGENT_RULES)


def test_explicit_user_rule_hiding_refds_is_respected(tmp_path: Path) -> None:
    ig = tmp_path / ".ignore"
    ig.write_text("refds/\n", encoding="utf-8")
    res = ensure_agent_ignore(tmp_path)
    assert res.status == "skipped_user_rule"
    assert res.warning and "refds/" in res.warning
    assert ig.read_text(encoding="utf-8") == "refds/\n"


def test_symlinked_ignore_is_never_followed(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("untouched\n", encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()
    try:
        (project / ".ignore").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks unavailable")
    res = ensure_agent_ignore(project)
    assert res.status == "skipped_error"
    assert res.warning
    assert outside.read_text(encoding="utf-8") == "untouched\n"


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_readonly_ignore_produces_warning(tmp_path: Path) -> None:
    ig = tmp_path / ".ignore"
    ig.write_text("*.tmp\n", encoding="utf-8")
    ig.chmod(0o444)
    try:
        res = ensure_agent_ignore(tmp_path)
        assert res.status == "skipped_readonly"
        assert res.warning and "!/refds/" in res.warning
        assert ig.read_text(encoding="utf-8") == "*.tmp\n"
    finally:
        ig.chmod(0o644)


def test_invalid_storage_name_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        ensure_agent_ignore(tmp_path, "../escape")
    assert not (tmp_path / ".ignore").exists()


# --- Startup, existing installations, settings ---------------------------------


def _run_cli_once(monkeypatch: pytest.MonkeyPatch, project: Path, *extra: str) -> int:
    monkeypatch.chdir(project)
    monkeypatch.setattr(cli, "open_browser_url", lambda url: True)
    monkeypatch.setattr(cli, "serve_until_interrupted", lambda server: server.server_close())
    return cli.run_cli(["--no-browser", *extra])


def test_startup_upgrades_existing_project_without_touching_gitignore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A project set up by an older REFdeck already lists refds/ in .gitignore."""
    gi = tmp_path / ".gitignore"
    gi.write_text("node_modules/\nrefds/\n", encoding="utf-8")
    (tmp_path / "refds").mkdir()
    (tmp_path / "refds" / "ref1.png").write_bytes(b"old")

    assert _run_cli_once(monkeypatch, tmp_path) == 0
    assert gi.read_text(encoding="utf-8") == "node_modules/\nrefds/\n"
    assert (tmp_path / ".ignore").read_text(encoding="utf-8").endswith(AGENT_RULES)
    assert (tmp_path / "refds" / "ref1.png").read_bytes() == b"old"


def test_startup_respects_custom_storage_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _run_cli_once(monkeypatch, tmp_path, "--storage", "shots") == 0
    assert (tmp_path / ".gitignore").read_text(encoding="utf-8") == "shots/\n"
    assert (tmp_path / ".ignore").read_text(encoding="utf-8").endswith(
        "!/shots/\n!/shots/**\n/shots/**/.refdeck_tmp_*\n"
    )


def test_auto_gitignore_off_leaves_all_ignore_files_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_user_settings({"auto_gitignore": False})
    assert _run_cli_once(monkeypatch, tmp_path) == 0
    assert not (tmp_path / ".gitignore").exists()
    assert not (tmp_path / ".ignore").exists()


def test_startup_warns_when_ignore_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / ".ignore").write_text("refds/\n", encoding="utf-8")
    assert _run_cli_once(monkeypatch, tmp_path) == 0
    assert "hides 'refds/'" in capsys.readouterr().err


def test_doctor_reports_agent_search_visibility(tmp_path: Path) -> None:
    def agent_check() -> tuple[str, str]:
        checks = collect_diagnostics(tmp_path)
        match = next(c for c in checks if c.name == "agent search")
        return match.status, match.detail

    ensure_gitignore(tmp_path)
    status, detail = agent_check()
    assert status == "warn" and "hides it" in detail

    ensure_agent_ignore(tmp_path)
    status, detail = agent_check()
    assert status == "ok" and ".ignore re-includes" in detail


# --- Browser API + full browser-upload-to-discovery flow -----------------------


def test_sync_action_reports_agent_ignore_status(tmp_path: Path) -> None:
    token = generate_session_token()
    client, config, _ = make_test_client(tmp_path, token)
    headers = {
        TOKEN_HEADER_NAME: token,
        "Origin": config.origin,
        "Sec-Fetch-Site": "same-origin",
        "Content-Type": "application/json",
    }
    try:
        first = client.post("/api/actions/gitignore", headers=headers, body=b"{}").json()
        assert first["status"] == "created"
        assert first["agent_ignore"] == {"status": "created", "warning": None}
        again = client.post("/api/actions/gitignore", headers=headers, body=b"{}").json()
        assert again["agent_ignore"]["status"] == "already_present"
    finally:
        client.close()


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_web_ui_sync_banner_surfaces_agent_ignore_warning() -> None:
    """Run the real app.js handler against stubbed DOM/fetch and read the banner."""
    repo = Path(__file__).resolve().parent.parent
    script = r"""
const fs = require("fs"), vm = require("vm");
const code = fs.readFileSync("refdeck/web/app.js", "utf8");
async function run(payload) {
  const els = {};
  const el = (id) => els[id] || (els[id] = {
    id, dataset: {}, style: {}, children: [], value: "", textContent: "", innerHTML: "",
    hidden: false, disabled: false, checked: false, files: [], listeners: {},
    classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
    addEventListener(ev, fn) { (this.listeners[ev] = this.listeners[ev] || []).push(fn); },
    removeEventListener() {}, setAttribute() {}, getAttribute() { return null; },
    removeAttribute() {}, appendChild(c) { this.children.push(c); return c; },
    replaceChildren() {}, querySelector() { return el("_q"); }, querySelectorAll() { return []; },
    focus() {}, click() {}, closest() { return null; }, contains() { return false; },
    scrollIntoView() {}, select() {}, remove() {}, insertBefore(c) { return c; },
    showModal() {}, close() {},
  });
  const ctx = {
    console, setTimeout: (fn) => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
    URL, URLSearchParams, Promise, Error, JSON, Math, Date, Set, Map, Array, Object, String,
    encodeURIComponent, decodeURIComponent, FormData: function () { this.append = () => {}; },
    location: { search: "?token=t", href: "http://127.0.0.1/?token=t", pathname: "/", origin: "http://127.0.0.1" },
    history: { replaceState() {} },
    localStorage: { getItem: () => null, setItem() {} },
    sessionStorage: { getItem: () => "t", setItem() {}, removeItem() {} },
    navigator: { clipboard: { writeText: async () => {} }, userAgent: "node" },
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    addEventListener() {}, removeEventListener() {},
    fetch: async (url) => ({
      ok: true, status: 200, headers: { get: () => "application/json" },
      json: async () => (String(url).includes("/api/actions/gitignore") ? payload : {}),
      text: async () => "{}",
    }),
    document: {
      getElementById: el, querySelector: () => el("_q"), querySelectorAll: () => [],
      createElement: (t) => el("_new_" + Math.random()), createTextNode: (t) => ({ t }),
      addEventListener(ev, fn) { if (ev === "DOMContentLoaded") fn(); }, body: el("_body"),
      documentElement: el("_root"), readyState: "complete",
    },
  };
  ctx.window = ctx;
  vm.runInNewContext(code, ctx);
  const btn = els["action-gitignore-btn"];
  for (const fn of (btn.listeners.click || [])) await fn({ preventDefault() {} });
  await new Promise((r) => setImmediate(r));
  return els["config-feedback"].textContent;
}
(async () => {
  const warn = await run({ status: "already_present", warning: null,
    agent_ignore: { status: "skipped_user_rule", warning: ".ignore hides 'refds/' on purpose" } });
  if (!warn.includes(".ignore hides 'refds/'")) throw new Error("warning not shown: " + warn);
  const ok = await run({ status: "created", warning: null,
    agent_ignore: { status: "created", warning: null } });
  if (!ok.includes(".gitignore status: created") || !ok.includes("agent file search) status: created"))
    throw new Error("status not shown: " + ok);
  const legacy = await run({ status: "already_present", warning: null });
  if (!legacy.includes(".gitignore status: already_present")) throw new Error("legacy: " + legacy);
  console.log("SYNC_BANNER_OK");
})().catch((e) => { console.error(e && e.stack || e); process.exit(1); });
"""
    proc = subprocess.run(
        ["node", "-e", script],
        cwd=str(repo),
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "SYNC_BANNER_OK" in proc.stdout


@needs_rg
@needs_git
def test_browser_upload_through_real_server_is_discoverable(tmp_path: Path) -> None:
    """End to end: `refdeck` process -> HTTP upload -> rg discovery + git exclusion."""
    project = tmp_path / "proj"
    project.mkdir()
    _git_init(project)
    (project / "main.py").write_text("print(1)\n", encoding="utf-8")

    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    env["PYTHONPATH"] = os.pathsep.join(
        [str(Path(__file__).resolve().parent.parent), env.get("PYTHONPATH", "")]
    )
    proc = subprocess.Popen(
        [sys.executable, "-m", "refdeck", "--no-browser"],
        cwd=project,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert proc.stdout is not None
    collected: list[str] = []
    try:
        upload_url = ""
        deadline = time.monotonic() + 15.0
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
        assert upload_url, "".join(collected)
        parsed = urlsplit(upload_url)
        token = parse_qs(parsed.query)["token"][0]
        base = f"{parsed.scheme}://{parsed.netloc}"

        body, content_type = encode_multipart(
            [("files", ("Screenshot_20261219.png", make_image_bytes("PNG"), "image/png"))]
        )
        req = urllib.request.Request(
            f"{base}/api/upload",
            data=body,
            headers={TOKEN_HEADER_NAME: token, "Content-Type": content_type},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            assert resp.status == 200
            uploaded = json.loads(resp.read())["uploaded"][0]

        rel = uploaded["relative_path"]
        assert rel == "refds/ref1.png"
        assert Path(uploaded["path"]) == project.resolve() / "refds" / "ref1.png"
        # The path the UI copies is exactly what agent file search lists.
        assert rel in _rg_files(project)
        assert not any(p.startswith("refds/") for p in _git_would_commit(project))
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGINT)
            try:
                proc.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
