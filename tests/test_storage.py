"""Tests for REFdeck storage engine, sequential naming, and symlink containment."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import errno
import os
from pathlib import Path

import pytest

from refdeck.storage import (
    InvalidReferenceNameError,
    ReferenceNotFoundError,
    StorageManager,
    StorageSecurityError,
    StorageUnavailableError,
    validate_reference_filename,
)
from tests.conftest import make_image_bytes, write_temp_image


def test_sequential_naming_and_lowest_gap_reuse(tmp_path: Path) -> None:
    storage = StorageManager(tmp_path)
    png_bytes = make_image_bytes("PNG")
    jpg_bytes = make_image_bytes("JPEG")
    webp_bytes = make_image_bytes("WEBP")

    ref1 = storage.commit_temp_file(write_temp_image(storage, png_bytes), ".png")
    ref2 = storage.commit_temp_file(write_temp_image(storage, jpg_bytes), ".jpg")
    ref3 = storage.commit_temp_file(write_temp_image(storage, webp_bytes), ".webp")

    assert ref1.name == "ref1.png"
    assert ref2.name == "ref2.jpg"
    assert ref3.name == "ref3.webp"
    assert ref1.path.read_bytes() == png_bytes

    # Delete ref2 -> ref3 must NOT be renamed; next upload reuses ref2.
    deleted = storage.delete_reference("ref2.jpg")
    assert deleted.name == "ref2.jpg"
    assert [r.name for r in storage.list_references()] == ["ref1.png", "ref3.webp"]
    assert (storage.storage_dir / "ref3.webp").read_bytes() == webp_bytes

    ref2_new = storage.commit_temp_file(write_temp_image(storage, png_bytes), ".png")
    assert ref2_new.name == "ref2.png"
    assert [r.name for r in storage.list_references()] == [
        "ref1.png",
        "ref2.png",
        "ref3.webp",
    ]


def test_duplicate_uploads_create_separate_references(tmp_path: Path) -> None:
    storage = StorageManager(tmp_path)
    payload = make_image_bytes("PNG")

    first = storage.commit_temp_file(write_temp_image(storage, payload), ".png")
    second = storage.commit_temp_file(write_temp_image(storage, payload), ".png")

    assert first.name == "ref1.png"
    assert second.name == "ref2.png"
    assert first.path.read_bytes() == payload
    assert second.path.read_bytes() == payload


def test_different_extensions_and_numeric_sorting(tmp_path: Path) -> None:
    storage = StorageManager(tmp_path)
    exts = [
        ("PNG", ".png"),
        ("JPEG", ".jpg"),
        ("WEBP", ".webp"),
        ("GIF", ".gif"),
        ("BMP", ".bmp"),
    ]
    for i in range(11):
        fmt, ext = exts[i % len(exts)]
        data = make_image_bytes(fmt)
        ref = storage.commit_temp_file(write_temp_image(storage, data), ext)
        assert ref.name == f"ref{i + 1}{ext}"

    listed = [r.name for r in storage.list_references()]
    assert listed[0].startswith("ref1.")
    assert listed[1].startswith("ref2.")
    assert listed[9].startswith("ref10.")
    assert listed[10].startswith("ref11.")


def test_concurrent_commits_receive_unique_filenames(tmp_path: Path) -> None:
    storage = StorageManager(tmp_path)
    payload = make_image_bytes("PNG")

    def worker(idx: int) -> str:
        temp_path = write_temp_image(storage, payload + bytes([idx % 256]))
        ref = storage.commit_temp_file(temp_path, ".png")
        return ref.name

    with ThreadPoolExecutor(max_workers=8) as pool:
        names = list(pool.map(worker, range(20)))

    assert len(set(names)) == 20
    assert sorted(int(n[3:-4]) for n in names) == list(range(1, 21))
    assert len(storage.list_references()) == 20


def test_hardlink_fallback_for_android_shared_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = StorageManager(tmp_path)
    payload = make_image_bytes("PNG")
    temp_path = write_temp_image(storage, payload)

    def fail_link(*_args, **_kwargs):
        raise PermissionError(errno.EPERM, "Hard links not permitted")

    monkeypatch.setattr(os, "link", fail_link, raising=False)

    ref = storage.commit_temp_file(temp_path, ".png")
    assert ref.name == "ref1.png"
    assert ref.path.read_bytes() == payload
    assert not temp_path.exists()


def test_rejects_symlink_storage_directory(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    (project / "refds").symlink_to(outside)

    with pytest.raises(StorageSecurityError):
        StorageManager(project)


def test_ignores_symlinks_and_arbitrary_files_in_storage(tmp_path: Path) -> None:
    storage = StorageManager(tmp_path)
    outside = tmp_path / "secret.txt"
    outside.write_text("do not delete", encoding="utf-8")

    # Symlink mimicking ref2.png and an unrelated non-reference file.
    (storage.storage_dir / "ref2.png").symlink_to(outside)
    (storage.storage_dir / "notes.html").write_text("<p>ignored</p>", encoding="utf-8")

    # Listing ignores both symlink and non-REFdeck file.
    assert storage.list_references() == []

    # Next upload skips occupied index 2 (taken by symlink entry) and uses ref1, then ref3.
    r1 = storage.commit_temp_file(write_temp_image(storage, make_image_bytes("PNG")), ".png")
    r3 = storage.commit_temp_file(write_temp_image(storage, make_image_bytes("PNG")), ".png")
    assert r1.name == "ref1.png"
    assert r3.name == "ref3.png"

    # Deleting symlink ref2.png must fail and leave outside untouched.
    with pytest.raises(InvalidReferenceNameError):
        storage.delete_reference("ref2.png")
    assert outside.read_text(encoding="utf-8") == "do not delete"


def test_invalid_reference_filenames_and_missing_delete(tmp_path: Path) -> None:
    storage = StorageManager(tmp_path)
    for bad_name in (
        "",
        "../secret.png",
        "ref0.png",
        "ref01.png",
        "ref1.exe",
        "ref1.html",
        ".gitignore",
        "ref1.png\x00.jpg",
        "nested/sub/ref1.png",
    ):
        with pytest.raises(InvalidReferenceNameError):
            validate_reference_filename(bad_name)
        with pytest.raises(InvalidReferenceNameError):
            storage.delete_reference(bad_name)

    with pytest.raises(InvalidReferenceNameError):
        validate_reference_filename("sub/ref1.png")
    with pytest.raises(ReferenceNotFoundError):
        storage.delete_reference("sub/ref1.png")
    with pytest.raises(ReferenceNotFoundError):
        storage.delete_reference("ref99.png")


def test_unwritable_or_missing_project_dir(tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist"
    with pytest.raises(StorageUnavailableError):
        StorageManager(missing)

    readonly_dir = tmp_path / "ro"
    readonly_dir.mkdir()
    readonly_dir.chmod(0o555)
    try:
        with pytest.raises(StorageUnavailableError):
            StorageManager(readonly_dir)
    finally:
        readonly_dir.chmod(0o755)
