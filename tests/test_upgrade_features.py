"""Tests for upgraded REFdeck formats, ZIP safety, groups, duplicates, preview, and CLIs."""

from __future__ import annotations

from io import BytesIO
import json
import os
from pathlib import Path
import struct
import time
import zipfile

import pytest

from refdeck import __version__, cli
from refdeck.config import TEMP_FILE_PREFIX
from refdeck.extra_cli import run_rdclean, run_rdclip, run_rdlist
from refdeck.security import TOKEN_HEADER_NAME, generate_session_token
from refdeck.session import build_session_record, get_active_session, write_session_record
from refdeck.storage import StorageManager
from tests.conftest import make_image_bytes, make_test_client


def _make_sample_pdf() -> bytes:
    return (
        b"%PDF-1.4\n"
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
        b"2 0 obj\n<< /Type /Pages /Count 0 >>\nendobj\n"
        b"xref\n0 3\ntrailer\n<< /Size 3 /Root 1 0 R >>\nstartxref\n0\n%%EOF\n"
    )


def _make_zip_bytes(entries: list[tuple[str, bytes, int, int]]) -> bytes:
    """Create a ZIP archive from (name, content, flag_bits, external_attr) tuples."""
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data, flags, ext_attr in entries:
            zi = zipfile.ZipInfo(name)
            zi.external_attr = ext_attr
            zf.writestr(zi, data)
            if flags:
                # Set flag_bits directly on stored ZipInfo before close writes Central Directory.
                zf.filelist[-1].flag_bits |= flags
    return buf.getvalue()


def test_svg_pdf_txt_md_validation_and_malicious_rejection(tmp_path: Path) -> None:
    token = generate_session_token()
    client, _, storage = make_test_client(tmp_path, token=token)
    try:
        headers = {TOKEN_HEADER_NAME: token}
        good_svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16"><rect width="16" height="16"/></svg>'
        good_pdf = _make_sample_pdf()
        good_md = b"# Design Notes\n\nCheck button padding.\n"
        good_txt = b"plain utf-8 line\n"

        for fname, mime, payload, expected_fmt in (
            ("icon_grid.svg", "image/svg+xml", good_svg, "SVG"),
            ("layout_spec.pdf", "application/pdf", good_pdf, "PDF"),
            ("notes.md", "text/markdown", good_md, "MD"),
            ("todo.txt", "text/plain", good_txt, "TXT"),
        ):
            r = client.post(
                "/api/upload",
                headers=headers,
                files=[("files", (fname, payload, mime))],
            )
            assert r.status_code == 200, r.text
            item = r.json()["uploaded"][0]
            assert item["format"] == expected_fmt
            assert Path(item["path"]).read_bytes() == payload

        # Reject unsafe SVG variants, truncated PDF, binary-as-txt, and text-as-png.
        bad_payloads = [
            ("xss.svg", "image/svg+xml", b"<svg><script>alert(1)</script></svg>"),
            ("onload.svg", "image/svg+xml", b'<svg onload="alert(1)"></svg>'),
            ("xxe.svg", "image/svg+xml", b'<!DOCTYPE svg [<!ENTITY xxe "boom">]><svg>&xxe;</svg>'),
            ("foreign.svg", "image/svg+xml", b"<svg><foreignObject><div>hi</div></foreignObject></svg>"),
            ("jsuri.svg", "image/svg+xml", b'<svg><a href="javascript:alert(1)"></a></svg>'),
            ("trunc.pdf", "application/pdf", b"%PDF-1.7\n1 0 obj\n"),
            ("bin.txt", "text/plain", b"hello\x00\xffworld"),
            ("spoof.png", "image/png", b"just plain ascii text"),
        ]
        for fname, mime, payload in bad_payloads:
            bad = client.post(
                "/api/upload",
                headers=headers,
                files=[("files", (fname, payload, mime))],
            )
            assert bad.status_code in (400, 415), f"{fname} returned {bad.status_code}"

        assert len(storage.list_references()) == 4
    finally:
        client.close()


def test_zip_collection_safe_extraction_and_bomb_defenses(tmp_path: Path) -> None:
    token = generate_session_token()
    client, _, storage = make_test_client(
        tmp_path,
        token=token,
        max_file_size_bytes=4096,
        max_zip_entries=3,
        max_zip_uncompressed_bytes=6000,
    )
    try:
        headers = {TOKEN_HEADER_NAME: token}
        png = make_image_bytes("PNG")
        md = b"# Collection\nHello\n"

        # 1. Valid ZIP (with __MACOSX junk ignored cleanly) extracts into target group.
        valid_zip = _make_zip_bytes(
            [
                ("bundle/hero_card.png", png, 0, 0o100644 << 16),
                ("bundle/readme.md", md, 0, 0o100644 << 16),
                ("__MACOSX/._hero_card.png", b"junk", 0, 0o100644 << 16),
            ]
        )
        ok = client.post(
            "/api/upload?group=sprint1",
            headers=headers,
            files=[("files", ("assets.zip", valid_zip, "application/zip"))],
        )
        assert ok.status_code == 200, ok.text
        names = [u["ref_key"] for u in ok.json()["uploaded"]]
        assert names == ["sprint1/hero_card.png", "sprint1/readme.md"]

        # 2. Traversal, symlinks, encrypted entries, nested ZIPs, HTML inside ZIP -> blocked.
        bad_zips = [
            _make_zip_bytes([("../escape.png", png, 0, 0o100644 << 16)]),
            _make_zip_bytes([("/abs.png", png, 0, 0o100644 << 16)]),
            _make_zip_bytes([("sym.png", b"/etc/passwd", 0, 0o120777 << 16)]),
            _make_zip_bytes([("secret.png", png, 0x1, 0o100644 << 16)]),
            _make_zip_bytes([("nested.zip", valid_zip, 0, 0o100644 << 16)]),
            _make_zip_bytes([("evil.html", b"<script>x</script>", 0, 0o100644 << 16)]),
        ]
        for zbytes in bad_zips:
            r = client.post(
                "/api/upload",
                headers=headers,
                files=[("files", ("bad.zip", zbytes, "application/zip"))],
            )
            assert r.status_code in (400, 415)

        # 3. ZIP bomb / uncompressed total limit > max_zip_uncompressed_bytes (6000) -> 413/400.
        big_txt = b"A" * 3500
        bomb_zip = _make_zip_bytes(
            [
                ("a.txt", big_txt, 0, 0),
                ("b.txt", big_txt, 0, 0),
            ]
        )
        r_bomb = client.post(
            "/api/upload",
            headers=headers,
            files=[("files", ("bomb.zip", bomb_zip, "application/zip"))],
        )
        assert r_bomb.status_code == 413

        # 4. Forged ZIP file_size header smaller than real payload aborted mid-stream.
        raw_zip = bytearray(
            _make_zip_bytes([("real.txt", b"X" * 3000, 0, 0)])
        )
        # Corrupt local & central directory uncompressed size bytes to claim 10 bytes.
        target_len_bytes = struct.pack("<I", 3000)
        forged_len_bytes = struct.pack("<I", 10)
        forged = bytes(raw_zip).replace(target_len_bytes, forged_len_bytes)
        r_forged = client.post(
            "/api/upload",
            headers=headers,
            files=[("files", ("forged.zip", forged, "application/zip"))],
        )
        assert r_forged.status_code == 400

        # Zero temp leaks.
        tmps = [p for p in storage.storage_dir.iterdir() if p.name.startswith(TEMP_FILE_PREFIX)]
        assert tmps == []
    finally:
        client.close()


def test_groups_move_search_sort_preview_and_sha256_dedup(tmp_path: Path) -> None:
    token = generate_session_token()
    client, config, storage = make_test_client(tmp_path, token=token)
    try:
        headers = {
            TOKEN_HEADER_NAME: token,
            "Origin": config.origin,
            "Sec-Fetch-Site": "same-origin",
        }
        png_a = make_image_bytes("PNG", color=(10, 20, 30))
        png_b = make_image_bytes("PNG", color=(40, 50, 60))
        md_doc = b"# Architecture\n" + (b"line\n" * 100)

        r1 = client.post(
            "/api/upload?group=ui",
            headers=headers,
            files=[("files", ("login_page.png", png_a, "image/png"))],
        )
        assert r1.status_code == 200
        assert r1.json()["uploaded"][0]["ref_key"] == "ui/login_page.png"

        time.sleep(0.02)
        r2 = client.post(
            "/api/upload",
            headers=headers,
            files=[
                ("files", ("alpha_notes.md", md_doc, "text/markdown")),
                ("files", ("shot.png", png_b, "image/png")),
            ],
        )
        assert r2.status_code == 200

        # SHA-256 duplicate detection skips saving duplicate png_a.
        r_dup = client.post(
            "/api/upload?detect_duplicates=1",
            headers=headers,
            files=[("files", ("duplicate.png", png_a, "image/png"))],
        )
        assert r_dup.status_code == 200
        assert r_dup.json()["uploaded"] == []
        assert r_dup.json()["duplicates"][0]["existing"]["ref_key"] == "ui/login_page.png"

        # Move alpha_notes.md into group 'docs' and ensure conflict check works.
        mv = client.post(
            "/api/references/move",
            headers={**headers, "Content-Type": "application/json"},
            body=json.dumps({"ref_key": "alpha_notes.md", "group": "docs"}).encode(),
        )
        assert mv.status_code == 200
        assert mv.json()["moved"]["ref_key"] == "docs/alpha_notes.md"

        # Search and sort queries.
        search_resp = client.get("/api/references?q=alpha", headers=headers).json()
        assert [i["ref_key"] for i in search_resp["references"]] == ["docs/alpha_notes.md"]

        sorted_name = client.get("/api/references?sort=name", headers=headers).json()
        assert [i["name"] for i in sorted_name["references"]] == [
            "alpha_notes.md",
            "login_page.png",
            "ref1.png",
        ]

        # Authenticated preview endpoint with CSP sandbox + bounded text truncation + traversal block.
        prev_ok = client.get(
            "/api/references/content?ref=docs/alpha_notes.md&max_bytes=20",
            headers=headers,
        )
        assert prev_ok.status_code == 200
        assert len(prev_ok.content) == 20
        assert prev_ok.headers.get("x-refdeck-truncated") == "1"
        assert "sandbox" in prev_ok.headers["content-security-policy"]

        assert client.get("/api/references/content?ref=../../etc/passwd", headers=headers).status_code == 400
        assert client.get("/api/references/content?ref=ui/login_page.png").status_code == 401
    finally:
        client.close()


def test_copy_formats_cli_and_list_formats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    storage = StorageManager(tmp_path)
    png_file = tmp_path / "tmp_src.png"
    tmp_p, fd = storage.create_temp_file()
    with os.fdopen(fd, "wb") as fh:
        fh.write(make_image_bytes("PNG"))
    ref_img = storage.commit_temp_file(tmp_p, ".png", preferred_stem="banner", group="ui", fmt="PNG")
    assert ref_img.relative_path == "refds/ui/banner.png"

    tmp_p2, fd2 = storage.create_temp_file()
    with os.fdopen(fd2, "wb") as fh:
        fh.write(_make_sample_pdf())
    ref_pdf = storage.commit_temp_file(tmp_p2, ".pdf", preferred_stem="spec", fmt="PDF")

    assert run_rdlist(["--directory", str(tmp_path), "--relative"]) == 0
    rel_out = capsys.readouterr().out.strip().splitlines()
    assert set(rel_out) == {"refds/spec.pdf", "refds/ui/banner.png"}

    assert run_rdlist(["--directory", str(tmp_path), "--markdown"]) == 0
    md_out = capsys.readouterr().out.strip().splitlines()
    assert set(md_out) == {"[spec.pdf](refds/spec.pdf)", "![banner](refds/ui/banner.png)"}

    copied: list[str] = []
    monkeypatch.setattr(
        "refdeck.extra_cli.copy_text",
        lambda txt: copied.append(txt) or type("Res", (), {"success": True, "backend": "mock", "error": None})(),
    )
    assert run_rdclip(["--directory", str(tmp_path), "--markdown", "ui/banner.png"]) == 0
    assert copied[-1] == "![banner](refds/ui/banner.png)"

    assert run_rdclip(["--directory", str(tmp_path), "--relative", "spec.pdf"]) == 0
    assert copied[-1] == ref_pdf.relative_path
    assert not png_file.exists()


def test_session_duplicate_instance_doctor_status_open_and_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # 1. Version subcommand
    assert cli.run_cli(["version", "--verbose"]) == 0
    ver_out = capsys.readouterr().out
    assert f"REFdeck v{__version__}" in ver_out
    assert "Python" in ver_out

    # 2. Duplicate server detection with real live socket + stale session recovery.
    client, config, storage = make_test_client(tmp_path, token=generate_session_token())
    try:
        rec = build_session_record(
            project_dir=tmp_path,
            storage_dir=storage.storage_dir,
            host=config.host,
            port=config.port,
            url=f"http://{config.host}:{config.port}/?token={config.token}",
            version=__version__,
        )
        write_session_record(rec)

        # Duplicate server start refused cleanly!
        rc_dup = cli.run_cli(["--directory", str(tmp_path), "--no-browser"])
        err_dup = capsys.readouterr().err
        assert rc_dup == 1
        assert "already running" in err_dup
        assert "refdeck open" in err_dup

        # Status shows running server without leaking token!
        assert cli.run_cli(["status", "--directory", str(tmp_path), "--json"]) == 0
        status_data = json.loads(capsys.readouterr().out)
        assert status_data["server_running"] is True
        assert status_data["server"]["port"] == config.port
        assert config.token not in json.dumps(status_data)

        # Open calls open_browser_url with active session URL!
        opened: list[str] = []
        monkeypatch.setattr(cli, "open_browser_url", lambda u: opened.append(u) or True)
        assert cli.run_cli(["open", "--directory", str(tmp_path)]) == 0
        assert opened == [rec.url]
        capsys.readouterr()

        # Doctor passes cleanly on healthy setup.
        assert cli.run_cli(["doctor", "--directory", str(tmp_path), "--json"]) == 0
        doc_data = json.loads(capsys.readouterr().out)
        assert doc_data["healthy"] is True
    finally:
        client.close()

    # Once closed, get_active_session cleans up stale unreachable session automatically!
    assert get_active_session(tmp_path.resolve(), cleanup_stale=True) is None

    # 3. Abandoned temp file cleanup & --older-than clean + custom storage folder.
    custom_mgr = StorageManager(tmp_path, storage_dir_name="my_refs")
    stale_tmp = custom_mgr.storage_dir / f"{TEMP_FILE_PREFIX}abandoned"
    stale_tmp.write_bytes(b"partial")
    old_mtime = time.time() - 7200
    os.utime(stale_tmp, (old_mtime, old_mtime))

    # Re-initializing StorageManager cleans abandoned temps > 1h automatically!
    StorageManager(tmp_path, storage_dir_name="my_refs")
    assert not stale_tmp.exists()

    # Fresh temp can still be cleaned explicitly with --temps, and aged refs with --older-than.
    fresh_tmp = custom_mgr.storage_dir / f"{TEMP_FILE_PREFIX}crash"
    fresh_tmp.write_bytes(b"half")
    t1, fd1 = custom_mgr.create_temp_file()
    with os.fdopen(fd1, "wb") as fh:
        fh.write(make_image_bytes("PNG"))
    old_ref = custom_mgr.commit_temp_file(t1, ".png")
    old_ts = time.time() - 86400 * 10
    os.utime(old_ref.path, (old_ts, old_ts))

    t2, fd2 = custom_mgr.create_temp_file()
    with os.fdopen(fd2, "wb") as fh:
        fh.write(make_image_bytes("PNG", color=(1, 2, 3)))
    new_ref = custom_mgr.commit_temp_file(t2, ".png")

    assert run_rdclean(["--directory", str(tmp_path), "--storage", "my_refs", "--older-than", "2d", "--temps", "--yes"]) == 0
    assert not old_ref.path.exists()
    assert not fresh_tmp.exists()
    assert new_ref.path.is_file()


def test_mobile_48mp_photo_and_utf8_multipart_filename(tmp_path: Path) -> None:
    from PIL import Image
    from refdeck.multipart import _parse_part_headers

    token = generate_session_token()
    client, config, storage = make_test_client(tmp_path, token=token)
    try:
        headers = {
            TOKEN_HEADER_NAME: token,
            "Origin": config.origin,
            "Sec-Fetch-Site": "same-origin",
        }
        # 48 MP smartphone camera dimensions (8000x6000) within 90 MP default cap.
        buf = BytesIO()
        Image.new("RGB", (8000, 6000), (20, 40, 60)).save(buf, format="JPEG", quality=40)
        r_cam = client.post(
            "/api/upload",
            headers=headers,
            files=[("files", ("IMG_20261212_115200.jpg", buf.getvalue(), "image/jpeg"))],
        )
        assert r_cam.status_code == 200, r_cam.text
        assert r_cam.json()["uploaded"][0]["name"] == "ref1.jpg"
        assert (storage.storage_dir / "ref1.jpg").is_file()

        # Raw UTF-8 filename inside Content-Disposition header decodes accurately.
        field, fname, ctype = _parse_part_headers(
            b'Content-Disposition: form-data; name="files"; filename="\xe6\x97\xa5\xe6\x9c\xac\xe8\xaa\x9e_ui.png"\r\n'
            b"Content-Type: image/png"
        )
        assert field == "files"
        assert fname == "日本語_ui.png"
        assert ctype == "image/png"
    finally:
        client.close()


def test_full_dark_mode_system_theme_and_project_dir_ui(tmp_path: Path) -> None:
    import re
    import shutil
    import subprocess

    token = generate_session_token()
    client, config, _storage = make_test_client(tmp_path, token=token)
    try:
        html_resp = client.get("/")
        assert html_resp.status_code == 200
        html_text = html_resp.text
        assert '<script src="/static/theme.js"></script>' in html_text
        assert 'id="project-dir"' in html_text
        assert 'id="theme-mode-group"' in html_text
        assert "https://" not in html_text
        # Project path must NOT be leaked in unauthenticated HTML shell.
        assert str(tmp_path) not in html_text
        # No inline script blocks violating script-src 'self'.
        for match in re.finditer(r"<script\b([^>]*)>(.*?)</script>", html_text, re.DOTALL | re.IGNORECASE):
            assert "src=" in match.group(1) and not match.group(2).strip()

        theme_js = client.get("/static/theme.js")
        assert theme_js.status_code == 200
        assert "prefers-color-scheme: dark" in theme_js.text

        css_resp = client.get("/static/style.css")
        assert css_resp.status_code == 200
        css_text = css_resp.text
        assert ':root[data-theme="dark"]' in css_text
        assert "@media (prefers-color-scheme: dark)" in css_text
        assert ':root:not([data-theme="light"])' in css_text
        assert "min-height: 100dvh;" in css_text
        assert ".hero-dir" in css_text
        assert "overflow-wrap: anywhere;" in css_text
        # Near-black dark palette & hierarchy + preserved accents & focus rings.
        for expected_token in (
            "--bg: #050608;",
            "--dot: #141720;",
            "--surface: #0a0c10;",
            "--surface-alt: #10131a;",
            "--input-bg: #07090d;",
            "--border: #222836;",
            "--btn-neutral-bg: #141821;",
            "--focus-ring: #7cc4fa;",
            "--yellow: #ffd84d;",
            "--blue: #7cc4fa;",
            "--purple: #b79cff;",
            "background: var(--input-bg);",
            ":focus-visible",
            ".rename-input-group:focus-within",
        ):
            assert expected_token in css_text
        # Neutral pill buttons follow CSS variables rather than hardcoded white in dark mode.
        assert ".pill-white { background: var(--btn-neutral-bg); color: var(--btn-neutral-ink); }" in css_text

        sess_resp = client.get(
            "/api/session",
            headers={
                TOKEN_HEADER_NAME: token,
                "Origin": config.origin,
                "Sec-Fetch-Site": "same-origin",
            },
        )
        assert sess_resp.status_code == 200
        assert sess_resp.json()["project_dir"] == str(tmp_path.resolve())
    finally:
        client.close()

    if shutil.which("node"):
        node_script = """
        const fs = require("fs");
        const vm = require("vm");
        const themeCode = fs.readFileSync("refdeck/web/theme.js", "utf8");

        function makeEnv({ systemDark, stored }) {
          const storage = new Map();
          if (stored !== undefined) storage.set("refdeck_theme_mode", stored);
          const session = new Map();
          const listeners = { change: [], DOMContentLoaded: [] };
          let bodyCls = new Set();
          const root = { dataset: {}, style: {} };
          const meta = { attrs: { content: "#faf8f3" }, setAttribute(k, v) { this.attrs[k] = v; } };
          const mql = {
            matches: systemDark,
            addEventListener(ev, fn) { if (ev === "change") listeners.change.push(fn); },
          };
          const ctx = {
            window: null,
            document: {
              documentElement: root,
              body: null,
              getElementById(id) { return id === "theme-color-meta" ? meta : null; },
            },
            localStorage: {
              getItem: (k) => (storage.has(k) ? storage.get(k) : null),
              setItem: (k, v) => storage.set(k, String(v)),
            },
            sessionStorage: {
              getItem: (k) => (session.has(k) ? session.get(k) : null),
              setItem: (k, v) => session.set(k, String(v)),
              removeItem: (k) => session.delete(k),
            },
            matchMedia: () => mql,
            addEventListener(ev, fn) { if (listeners[ev]) listeners[ev].push(fn); },
            Set,
          };
          ctx.window = ctx;
          vm.runInNewContext(themeCode, ctx);
          return { ctx, root, meta, storage, mql, listeners, bodyCls };
        }

        // 1. OS dark -> renders dark immediately without flash.
        const e1 = makeEnv({ systemDark: true });
        if (e1.root.dataset.theme !== "dark" || e1.root.dataset.themeMode !== "system") {
          throw new Error("Expected initial system dark");
        }
        if (e1.meta.attrs.content !== "#050608") throw new Error("Expected near-black dark theme-color");

        // 2. Manual light override persists across reload even on dark OS.
        e1.ctx.REFdeckTheme.setMode("light");
        if (e1.storage.get("refdeck_theme_mode") !== "light") throw new Error("Expected persisted light");
        const e1Reload = makeEnv({ systemDark: true, stored: e1.storage.get("refdeck_theme_mode") });
        if (e1Reload.root.dataset.theme !== "light" || e1Reload.root.dataset.themeMode !== "light") {
          throw new Error("Expected persisted light override after reload");
        }
        if (e1Reload.meta.attrs.content !== "#faf8f3") throw new Error("Expected light theme-color");

        // 3. Switching back to system tracks live OS changes automatically.
        e1Reload.ctx.REFdeckTheme.setMode("system");
        if (e1Reload.root.dataset.theme !== "dark") throw new Error("Expected system->dark");
        e1Reload.mql.matches = false;
        e1Reload.listeners.change.forEach((fn) => fn({ matches: false }));
        if (e1Reload.root.dataset.theme !== "light") throw new Error("Expected live switch to light");

        // 4. Manual dark override persists on light OS, and cycle on system flips cleanly.
        e1Reload.ctx.REFdeckTheme.cycleMode();
        if (e1Reload.root.dataset.theme !== "dark" || e1Reload.root.dataset.themeMode !== "dark") {
          throw new Error("Expected cycle to dark on light OS");
        }
        const e2Reload = makeEnv({ systemDark: false, stored: e1Reload.storage.get("refdeck_theme_mode") });
        if (e2Reload.root.dataset.theme !== "dark" || e2Reload.root.dataset.themeMode !== "dark") {
          throw new Error("Expected persisted dark override on light OS");
        }
        console.log("THEME_JS_VERIFIED_OK");
        """
        proc = subprocess.run(
            ["node", "-e", node_script],
            cwd=str(Path(__file__).resolve().parent.parent),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr + proc.stdout
        assert "THEME_JS_VERIFIED_OK" in proc.stdout
