"""Tests for safe .gitignore management."""

from __future__ import annotations

from pathlib import Path

from refdeck.storage import ensure_gitignore


def test_creates_missing_gitignore(tmp_path: Path) -> None:
    res = ensure_gitignore(tmp_path)
    assert res.status == "created"
    assert res.warning is None
    assert (tmp_path / ".gitignore").read_text(encoding="utf-8") == "refds/\n"


def test_preserves_existing_content_without_trailing_newline(tmp_path: Path) -> None:
    gi = tmp_path / ".gitignore"
    gi.write_text("# Python\n__pycache__/\n.env", encoding="utf-8")

    res = ensure_gitignore(tmp_path)
    assert res.status == "updated"
    assert res.warning is None
    assert gi.read_text(encoding="utf-8") == "# Python\n__pycache__/\n.env\nrefds/\n"


def test_preserves_crlf_line_endings(tmp_path: Path) -> None:
    gi = tmp_path / ".gitignore"
    gi.write_bytes(b"dist/\r\nbuild/\r\n")

    res = ensure_gitignore(tmp_path)
    assert res.status == "updated"
    assert gi.read_bytes() == b"dist/\r\nbuild/\r\nrefds/\r\n"


def test_does_not_duplicate_existing_entry(tmp_path: Path) -> None:
    for entry in ("refds/", "refds", "/refds/", "/refds"):
        proj = tmp_path / entry.strip("/")
        proj.mkdir(exist_ok=True)
        gi = proj / ".gitignore"
        original = f"node_modules/\n{entry}\n*.log\n"
        gi.write_text(original, encoding="utf-8")

        res = ensure_gitignore(proj)
        assert res.status == "already_present"
        assert gi.read_text(encoding="utf-8") == original


def test_ignores_commented_refds_and_appends_real_rule(tmp_path: Path) -> None:
    gi = tmp_path / ".gitignore"
    gi.write_text("# refds/\n*.pyc\n", encoding="utf-8")

    res = ensure_gitignore(tmp_path)
    assert res.status == "updated"
    assert gi.read_text(encoding="utf-8") == "# refds/\n*.pyc\nrefds/\n"


def test_readonly_gitignore_produces_warning(tmp_path: Path) -> None:
    gi = tmp_path / ".gitignore"
    gi.write_text("*.tmp\n", encoding="utf-8")
    gi.chmod(0o444)
    try:
        res = ensure_gitignore(tmp_path)
        assert res.status == "skipped_readonly"
        assert res.warning is not None
        assert "refds/" in res.warning
        assert gi.read_text(encoding="utf-8") == "*.tmp\n"
    finally:
        gi.chmod(0o644)


def test_symlink_gitignore_is_never_modified(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("untouched\n", encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()
    (project / ".gitignore").symlink_to(outside)

    res = ensure_gitignore(project)
    assert res.status == "skipped_error"
    assert res.warning is not None
    assert outside.read_text(encoding="utf-8") == "untouched\n"
