"""Regression tests for the reliability audit fixes (error handling, cleanup, consistency)."""

from __future__ import annotations

import io
from pathlib import Path
import zipfile

from refdeck.config import TEMP_FILE_PREFIX
from refdeck.security import TOKEN_HEADER_NAME, generate_session_token
from refdeck.storage import StorageError, StorageFullError
from tests.conftest import make_image_bytes, make_test_client


def _temp_files(storage) -> list[Path]:
    return [p for p in storage.storage_dir.iterdir() if p.name.startswith(TEMP_FILE_PREFIX)]


def _fail_nth_commit(storage, n: int, exc: Exception):
    original = storage.commit_temp_file
    calls = {"n": 0}

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == n:
            raise exc
        return original(*args, **kwargs)

    storage.commit_temp_file = flaky


# --- H1: web "Clear All References" with groups --------------------------------


def test_web_clean_deletes_grouped_references(tmp_path: Path) -> None:
    deleted_events: list[list[str]] = []
    token = generate_session_token()
    client, config, storage = make_test_client(
        tmp_path,
        token=token,
        on_delete=lambda refs: deleted_events.append([r.ref_key for r in refs]),
    )
    try:
        headers = {TOKEN_HEADER_NAME: config.token}
        png = make_image_bytes("PNG")
        for query in ("", "?group=ui", "?group=docs"):
            resp = client.post(
                "/api/upload" + query,
                headers=headers,
                files=[("files", ("IMG_0001.png", png, "image/png"))],
            )
            assert resp.status_code == 200
        assert {r.ref_key for r in storage.list_references()} == {
            "ref1.png",
            "ui/ref1.png",
            "docs/ref1.png",
        }

        resp = client.post("/api/actions/clean", headers=headers, body=b'{"confirm": true}')
        assert resp.status_code == 200, resp.text
        assert resp.json()["deleted_count"] == 3
        assert storage.list_references() == []
        assert len(deleted_events) == 1
        assert sorted(deleted_events[0]) == ["docs/ref1.png", "ref1.png", "ui/ref1.png"]
    finally:
        client.close()


def test_web_clean_reports_partial_failure_and_notifies(tmp_path: Path) -> None:
    deleted_events: list[list[str]] = []
    token = generate_session_token()
    client, config, storage = make_test_client(
        tmp_path,
        token=token,
        on_delete=lambda refs: deleted_events.append([r.ref_key for r in refs]),
    )
    try:
        headers = {TOKEN_HEADER_NAME: config.token}
        png = make_image_bytes("PNG")
        for query in ("", "?group=ui"):
            client.post(
                "/api/upload" + query,
                headers=headers,
                files=[("files", ("IMG_0001.png", png, "image/png"))],
            )

        original_delete = storage.delete_reference

        def flaky_delete(ref_key: str):
            if ref_key == "ui/ref1.png":
                raise StorageError("Unable to delete reference file.")
            return original_delete(ref_key)

        storage.delete_reference = flaky_delete
        resp = client.post("/api/actions/clean", headers=headers, body=b'{"confirm": true}')
        assert resp.status_code == 500
        body = resp.json()
        assert body["deleted_count"] == 1
        assert body["failed"][0]["ref_key"] == "ui/ref1.png"
        assert deleted_events == [["ref1.png"]]
    finally:
        client.close()


# --- H2: unexpected storage error mid-batch -------------------------------------


def test_storage_error_mid_batch_reports_per_file_and_cleans_temps(tmp_path: Path) -> None:
    uploaded_events: list[list[str]] = []
    token = generate_session_token()
    client, config, storage = make_test_client(
        tmp_path,
        token=token,
        on_upload=lambda refs: uploaded_events.append([r.ref_key for r in refs]),
    )
    try:
        _fail_nth_commit(storage, 2, StorageError("Unable to save reference file."))
        files = [
            ("files", (f"photo_{n}.png", make_image_bytes("PNG", color=(n, 1, 2)), "image/png"))
            for n in range(3)
        ]
        resp = client.post("/api/upload", headers={TOKEN_HEADER_NAME: config.token}, files=files)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert len(data["uploaded"]) == 2
        assert len(data["errors"]) == 1
        assert data["errors"][0]["original_name"] == "photo_1.png"
        assert data["errors"][0]["status_code"] == 500
        assert len(uploaded_events) == 1 and len(uploaded_events[0]) == 2
        assert _temp_files(storage) == []
        assert len(storage.list_references()) == 2
    finally:
        client.close()


def test_oserror_during_validation_is_reported_not_500(tmp_path: Path, monkeypatch) -> None:
    import refdeck.uploader as uploader_mod

    original = uploader_mod.validate_image_file
    calls = {"n": 0}

    def flaky_validate(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("I/O error")
        return original(*args, **kwargs)

    monkeypatch.setattr(uploader_mod, "validate_image_file", flaky_validate)
    token = generate_session_token()
    client, config, storage = make_test_client(tmp_path, token=token)
    try:
        files = [
            ("files", ("photo_a.png", make_image_bytes("PNG", color=(1, 1, 1)), "image/png")),
            ("files", ("photo_b.png", make_image_bytes("PNG", color=(2, 2, 2)), "image/png")),
        ]
        resp = client.post("/api/upload", headers={TOKEN_HEADER_NAME: config.token}, files=files)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert len(data["uploaded"]) == 1
        assert data["errors"][0]["original_name"] == "photo_a.png"
        assert _temp_files(storage) == []
    finally:
        client.close()


# --- H3: ZIP member commit failure keeps earlier members ------------------------


def _zip_of_pngs(count: int) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for n in range(count):
            zf.writestr(f"shot_{n}.png", make_image_bytes("PNG", color=(n, 9, 9)))
    return buf.getvalue()


def test_zip_member_commit_failure_reports_saved_members(tmp_path: Path) -> None:
    token = generate_session_token()
    client, config, storage = make_test_client(tmp_path, token=token)
    try:
        _fail_nth_commit(storage, 2, StorageFullError("Insufficient disk space while saving file."))
        resp = client.post(
            "/api/upload",
            headers={TOKEN_HEADER_NAME: config.token},
            files=[("files", ("bundle.zip", _zip_of_pngs(3), "application/zip"))],
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert len(data["uploaded"]) == 2
        assert len(data["errors"]) == 1
        assert data["errors"][0]["status_code"] == 507
        assert data["errors"][0]["original_name"].startswith("bundle.zip/")
        assert len(storage.list_references()) == 2
        assert _temp_files(storage) == []
    finally:
        client.close()


# --- M1: live limits are snapshotted instead of re-read per chunk ---------------


def _multi_chunk_png(chunks: int = 40) -> bytes:
    import struct
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    width = height = 64
    comp = zlib.compress(b"".join(b"\x00" + bytes(width * 3) for _ in range(height)))
    step = max(1, len(comp) // chunks)
    idats = b"".join(chunk(b"IDAT", comp[i : i + step]) for i in range(0, len(comp), step))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + idats + chunk(b"IEND", b"")


def test_png_validation_reads_settings_at_most_once_per_limit(tmp_path: Path, monkeypatch) -> None:
    import refdeck.config as config_mod
    from refdeck.config import RefdeckConfig
    from refdeck.uploader import validate_image_file

    calls = {"n": 0}
    real_load = config_mod.load_user_settings

    def counting_load():
        calls["n"] += 1
        return real_load()

    monkeypatch.setattr(config_mod, "load_user_settings", counting_load)
    png_path = tmp_path / "multi.png"
    png_path.write_bytes(_multi_chunk_png(40))
    assert validate_image_file(png_path, RefdeckConfig(project_dir=tmp_path, port=1, token="x")) == "PNG"
    # One read per live limit (size + file count) regardless of chunk count.
    assert calls["n"] <= 2


def test_pinned_config_keeps_explicit_limits(tmp_path: Path) -> None:
    from refdeck.config import RefdeckConfig

    cfg = RefdeckConfig(project_dir=tmp_path, port=1, token="x", max_file_size_bytes=123, max_files_per_request=4)
    assert cfg.pinned() is cfg
    live = RefdeckConfig(project_dir=tmp_path, port=1, token="x").pinned()
    assert live.max_file_size_bytes == 15 * 1024 * 1024
    assert live.max_files_per_request == 20


# --- M2: explicit temp cleanup must not delete in-flight uploads ----------------


def _make_temp(storage, age_seconds: float = 0) -> Path:
    import os
    import time

    temp_path, fd = storage.create_temp_file()
    os.write(fd, b"partial upload")
    os.close(fd)
    if age_seconds:
        old = time.time() - age_seconds
        os.utime(temp_path, (old, old))
    return temp_path


def test_rdclean_temps_keeps_fresh_temps_while_server_active(tmp_path: Path) -> None:
    import socket

    from refdeck.extra_cli import run_rdclean
    from refdeck.session import build_session_record, remove_session_record, write_session_record
    from refdeck.storage import StorageManager

    other_process = StorageManager(tmp_path)
    fresh = _make_temp(other_process)
    stale = _make_temp(other_process, age_seconds=3 * 3600)

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    try:
        write_session_record(
            build_session_record(
                project_dir=tmp_path,
                storage_dir=other_process.storage_dir,
                host="127.0.0.1",
                port=port,
                url=f"http://127.0.0.1:{port}/",
                version="test",
            )
        )
        assert run_rdclean(["--directory", str(tmp_path), "--temps"]) == 0
        assert fresh.exists(), "in-flight temp file of the running server was deleted"
        assert not stale.exists()
    finally:
        remove_session_record(tmp_path)
        listener.close()

    # Without an active server every temp file is an orphan and is removed (unchanged behaviour).
    assert run_rdclean(["--directory", str(tmp_path), "--temps"]) == 0
    assert not fresh.exists()


# --- M3: inspection commands are non-mutating and work on read-only storage -----


def test_inspection_commands_do_not_sweep_or_probe(tmp_path: Path, capsys) -> None:
    from refdeck.cli import run_status
    from refdeck.doctor import run_doctor
    from refdeck.extra_cli import run_rdclip, run_rdlist
    from refdeck.storage import StorageManager

    storage = StorageManager(tmp_path)
    old_temp = _make_temp(storage, age_seconds=3 * 3600)  # older than auto-sweep age
    (storage.storage_dir / "ref1.txt").write_text("hello\n", encoding="utf-8")
    before = sorted(p.name for p in storage.storage_dir.iterdir())

    assert run_rdlist(["--directory", str(tmp_path), "--paths"]) == 0
    assert run_status(["--directory", str(tmp_path), "--json"]) == 0
    run_doctor(["--directory", str(tmp_path), "--json"])
    run_rdclip(["--directory", str(tmp_path)])
    capsys.readouterr()

    assert old_temp.exists()
    assert sorted(p.name for p in storage.storage_dir.iterdir()) == before


def test_read_only_storage_lists_when_not_writable(tmp_path: Path, monkeypatch) -> None:
    import pytest

    import refdeck.storage as storage_mod
    from refdeck.storage import StorageManager, StorageUnavailableError

    StorageManager(tmp_path)
    monkeypatch.setattr(storage_mod, "_is_writable_path", lambda *_a, **_k: False)
    with pytest.raises(StorageUnavailableError):
        StorageManager(tmp_path)
    ro = StorageManager(tmp_path, read_only=True)
    assert ro.list_references() == []


def test_read_only_storage_never_creates_directory(tmp_path: Path) -> None:
    import pytest

    from refdeck.storage import StorageManager, StorageUnavailableError

    with pytest.raises(StorageUnavailableError):
        StorageManager(tmp_path, read_only=True)
    assert not (tmp_path / "refds").exists()


# --- M4: storage folder change reports that a restart is required ----------------


def test_config_storage_dir_change_flags_restart(tmp_path: Path) -> None:
    import json

    token = generate_session_token()
    client, config, storage = make_test_client(tmp_path, token=token)
    try:
        headers = {TOKEN_HEADER_NAME: config.token, "Content-Type": "application/json"}
        same = client.post("/api/config", headers=headers, body=json.dumps({"rename_enabled": False}).encode())
        assert same.status_code == 200
        assert same.json()["restart_required"] is False

        changed = client.post("/api/config", headers=headers, body=json.dumps({"storage_dir": "assets"}).encode())
        body = changed.json()
        assert changed.status_code == 200
        assert body["restart_required"] is True
        assert body["active_storage_dir"] == "refds"
        assert body["settings"]["storage_dir"] == "assets"
    finally:
        client.close()


# --- M5: shim installer never overwrites unrelated executables -------------------


def test_install_shims_refuses_to_clobber_foreign_binary(tmp_path: Path) -> None:
    import pytest

    from refdeck.commands_config import (
        CommandConfigError,
        install_command_shims,
        validate_commands_mapping,
    )

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    foreign = bin_dir / "git"
    foreign.write_text("#!/bin/sh\necho real git\n", encoding="utf-8")
    cfg = validate_commands_mapping({"commands": {}, "aliases": {"list": ["git"]}})

    with pytest.raises(CommandConfigError, match="Refusing to overwrite"):
        install_command_shims(bin_dir, cfg)
    assert foreign.read_text(encoding="utf-8") == "#!/bin/sh\necho real git\n"
    # Nothing was written when the pre-check failed.
    assert sorted(p.name for p in bin_dir.iterdir()) == ["git"]


def test_install_shims_replaces_own_and_pip_launchers(tmp_path: Path) -> None:
    from refdeck.commands_config import install_command_shims, validate_commands_mapping

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    pip_script = bin_dir / "refdeck"
    pip_script.write_text("#!/usr/bin/python\nfrom refdeck.cli import main\nmain()\n", encoding="utf-8")
    cfg = validate_commands_mapping({})
    install_command_shims(bin_dir, cfg)
    assert "-m refdeck.cli" in pip_script.read_text(encoding="utf-8")
    # Re-running over our own wrappers is idempotent.
    install_command_shims(bin_dir, cfg)


# --- L2: committed files get the same mode via link or copy --------------------


def test_committed_reference_mode_consistent_for_link_and_copy(tmp_path: Path, monkeypatch) -> None:
    import errno
    import os
    import stat

    import pytest

    import refdeck.storage as storage_mod
    from refdeck.storage import StorageManager
    from tests.conftest import write_temp_image

    if os.name != "posix":
        pytest.skip("POSIX file modes only")
    expected = 0o644 & ~storage_mod._PROCESS_UMASK

    storage = StorageManager(tmp_path)
    linked = storage.commit_temp_file(write_temp_image(storage, make_image_bytes("PNG")), ".png")
    assert stat.S_IMODE(linked.path.stat().st_mode) == expected

    def no_link(*_a, **_k):
        raise OSError(errno.EPERM, "hard links unsupported (e.g. Android shared storage)")

    monkeypatch.setattr(os, "link", no_link)
    copied = storage.commit_temp_file(
        write_temp_image(storage, make_image_bytes("PNG", color=(9, 9, 9))), ".png"
    )
    assert stat.S_IMODE(copied.path.stat().st_mode) == expected


# --- L3: duplicate detection only hashes same-size candidates -------------------


def test_duplicate_check_skips_different_size_files(tmp_path: Path, monkeypatch) -> None:
    import refdeck.storage as storage_mod
    from refdeck.storage import StorageManager
    from tests.conftest import write_temp_image

    storage = StorageManager(tmp_path)
    small = make_image_bytes("PNG", size=(4, 4))
    big = make_image_bytes("PNG", size=(64, 64), noisy=True)
    storage.commit_temp_file(write_temp_image(storage, small), ".png")
    storage.commit_temp_file(write_temp_image(storage, big), ".png")

    hashed: list[Path] = []
    real = storage_mod.compute_file_sha256
    monkeypatch.setattr(storage_mod, "compute_file_sha256", lambda p: (hashed.append(p), real(p))[1])

    import hashlib

    digest = hashlib.sha256(small).hexdigest()
    dup = storage.find_duplicate_by_sha256(digest, size_bytes=len(small))
    assert dup is not None and dup.name == "ref1.png"
    assert len(hashed) == 1  # the 64x64 file was never hashed
    # Legacy call without size still works.
    assert storage.find_duplicate_by_sha256(digest) is not None


def test_duplicate_upload_still_detected_end_to_end(tmp_path: Path) -> None:
    token = generate_session_token()
    client, config, storage = make_test_client(tmp_path, token=token, detect_duplicates=True)
    try:
        headers = {TOKEN_HEADER_NAME: config.token}
        png = make_image_bytes("PNG")
        first = client.post("/api/upload", headers=headers, files=[("files", ("a_logo.png", png, "image/png"))])
        second = client.post("/api/upload", headers=headers, files=[("files", ("b_logo.png", png, "image/png"))])
        assert first.status_code == 200 and len(first.json()["uploaded"]) == 1
        assert second.status_code == 200
        assert second.json()["uploaded"] == []
        assert second.json()["duplicates"][0]["existing"]["name"] == first.json()["uploaded"][0]["name"]
    finally:
        client.close()


# --- L4: memory-mapped validators behave like the bytes path --------------------


def test_validators_work_with_and_without_mmap(tmp_path: Path, monkeypatch) -> None:
    import mmap

    from refdeck.config import RefdeckConfig
    from refdeck.uploader import UploadError, validate_image_file

    cfg = RefdeckConfig(project_dir=tmp_path, port=1, token="x")
    samples = {fmt: make_image_bytes(fmt) for fmt in ("JPEG", "GIF", "BMP", "WEBP", "PNG")}

    def check_all() -> None:
        for fmt, data in samples.items():
            good = tmp_path / f"ok.{fmt.lower()}"
            good.write_bytes(data)
            assert validate_image_file(good, cfg) == fmt
            bad = tmp_path / f"bad.{fmt.lower()}"
            bad.write_bytes(data[: len(data) // 2])
            try:
                validate_image_file(bad, cfg)
            except UploadError:
                pass
            else:
                raise AssertionError(f"truncated {fmt} accepted")

    check_all()

    def no_mmap(*_a, **_k):
        raise OSError("mmap unsupported on this filesystem")

    monkeypatch.setattr(mmap, "mmap", no_mmap)
    check_all()


# --- L5: Termux clipboard gets a longer timeout ---------------------------------


def test_termux_clipboard_uses_longer_timeout(monkeypatch) -> None:
    import refdeck.clipboard as clip

    seen: dict[str, float] = {}
    monkeypatch.setattr(clip.shutil, "which", lambda name: "/usr/bin/termux-clipboard-set" if name == "termux-clipboard-set" else None)

    def fake_run(cmd, backend, text, timeout_seconds=1.5, **_k):
        seen["timeout"] = timeout_seconds
        return clip.ClipboardResult(success=True, backend=backend)

    monkeypatch.setattr(clip, "_run_clipboard_command", fake_run)
    assert clip.copy_text("/tmp/x.png").success
    assert seen["timeout"] >= 5.0


# --- L6: concurrent settings saves don't lose updates; temp removed on failure ---


def test_concurrent_settings_saves_are_serialized(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    from refdeck.config import load_user_settings, save_user_settings

    keys = ["rename_enabled", "auto_clipboard", "auto_gitignore", "open_browser_default", "detect_duplicates"]
    targets = {"rename_enabled": False, "auto_clipboard": False, "auto_gitignore": False,
               "open_browser_default": False, "detect_duplicates": True}
    for _ in range(5):
        save_user_settings({"rename_enabled": True, "auto_clipboard": True, "auto_gitignore": True,
                            "open_browser_default": True, "detect_duplicates": False})
        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(lambda k: save_user_settings({k: targets[k]}), keys))
        final = load_user_settings()
        assert {k: final[k] for k in keys} == targets


def test_settings_temp_file_removed_when_replace_fails(tmp_path: Path, monkeypatch) -> None:
    import os

    import pytest

    import refdeck.config as config_mod

    def failing_replace(*_a, **_k):
        raise OSError("disk error")

    monkeypatch.setattr(config_mod.os, "replace", failing_replace)
    with pytest.raises(OSError):
        config_mod.save_user_settings({"rename_enabled": False})
    leftovers = [p for p in config_mod.get_user_config_dir().iterdir() if p.name.startswith(".settings_tmp_")]
    assert leftovers == []
    monkeypatch.setattr(config_mod.os, "replace", os.replace)


def test_settings_file_is_owner_only_and_never_written_through_symlinks(tmp_path: Path, monkeypatch) -> None:
    import os
    import stat

    import pytest

    import refdeck.config as config_mod

    config_mod.save_user_settings({"rename_enabled": False})
    settings_path = config_mod.get_settings_path()
    assert config_mod.load_user_settings()["rename_enabled"] is False
    if os.name == "posix":
        assert stat.S_IMODE(settings_path.stat().st_mode) == 0o600

    # A planted temp-name symlink must never be followed (O_EXCL | O_NOFOLLOW),
    # and the failed save must not delete what it did not create.
    victim = tmp_path / "victim.txt"
    victim.write_text("untouched", encoding="utf-8")
    planted = settings_path.parent / ".settings_tmp_planted.json"
    try:
        planted.symlink_to(victim)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this platform")

    monkeypatch.setattr(config_mod.secrets, "token_hex", lambda _n=6: "planted")
    with pytest.raises(FileExistsError):
        config_mod.save_user_settings({"rename_enabled": True})
    assert victim.read_text(encoding="utf-8") == "untouched"
    assert planted.is_symlink()
    assert config_mod.load_user_settings()["rename_enabled"] is False


# --- L7: a --force instance restores the original session record on exit ---------


def test_forced_instance_restores_previous_session(tmp_path: Path) -> None:
    from refdeck.cli import _restore_previous_session
    from refdeck.session import (
        SessionRecord,
        get_active_session,
        is_process_alive,
        remove_session_record,
        write_session_record,
    )
    from tests.conftest import running_server_process

    # The "original" server is a real separate process that owns its listening
    # socket and accepts connections, so the recorded PID and port belong together.
    with running_server_process() as (server_pid, port):
        original = SessionRecord(
            pid=server_pid,
            project_dir=str(tmp_path.resolve()),
            storage_dir=str(tmp_path / "refds"),
            host="127.0.0.1",
            port=port,
            url=f"http://127.0.0.1:{port}/",
            started_at=1.0,
            version="test",
        )
        try:
            write_session_record(original)
            assert get_active_session(tmp_path, cleanup_stale=False) == original
            # Forced instance took over the record and then removed it on exit.
            remove_session_record(tmp_path)
            assert get_active_session(tmp_path, cleanup_stale=False) is None
            _restore_previous_session(original)
            restored = get_active_session(tmp_path, cleanup_stale=False)
            assert restored == original
        finally:
            remove_session_record(tmp_path)

    # The original has exited: its record is never resurrected.
    assert not is_process_alive(server_pid)
    _restore_previous_session(original)
    assert get_active_session(tmp_path, cleanup_stale=False) is None
