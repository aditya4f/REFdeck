"""Additional REFdeck utility commands: rdlist, rdclean, rdconfig, and rdclip."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from refdeck import __version__
from refdeck.clipboard import copy_text
from refdeck.config import (
    DEFAULT_USER_SETTINGS,
    STORAGE_DIR_NAME,
    load_user_settings,
    reset_user_settings,
    save_user_settings,
)
from refdeck.storage import StorageError, StorageManager


def _format_size(size_bytes: int) -> str:
    """Format byte count for concise terminal output."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{round(size_bytes / 1024)} KB"
    return f"{size_bytes / (1024 * 1024):.1f} MB"


def _parse_bool_str(raw: str) -> bool:
    """Parse flexible boolean text values (ON/OFF, true/false, 1/0)."""
    norm = raw.strip().lower()
    if norm in ("on", "true", "1", "yes"):
        return True
    if norm in ("off", "false", "0", "no"):
        return False
    raise ValueError(f"Invalid boolean value {raw!r}. Use ON/OFF or true/false.")


def _open_existing_storage(directory: Path | None) -> StorageManager | None:
    """Open StorageManager only if `refds/` already exists in directory."""
    target = (directory if directory is not None else Path.cwd()).resolve()
    storage_path = target / STORAGE_DIR_NAME
    if not storage_path.exists() and not storage_path.is_symlink():
        return None
    return StorageManager(project_dir=target)


def run_rdlist(argv: list[str] | None = None) -> int:
    """List uploaded references inside the project's `refds/` folder."""
    parser = argparse.ArgumentParser(
        prog="rdlist",
        description=f"List uploaded reference images in {STORAGE_DIR_NAME}/.",
    )
    parser.add_argument(
        "-d",
        "--directory",
        type=Path,
        default=None,
        help="Project directory (default: current directory).",
    )
    parser.add_argument(
        "--paths",
        action="store_true",
        help="Print only absolute file paths, one per line.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output references as JSON.",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"REFdeck v{__version__}",
    )
    args = parser.parse_args(argv)

    try:
        storage = _open_existing_storage(args.directory)
        refs = storage.list_references() if storage is not None else []
    except StorageError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        payload = [
            {
                "name": ref.name,
                "relative_path": ref.relative_path,
                "path": str(ref.path),
                "size_bytes": ref.size_bytes,
                "modified_at": ref.modified_at,
            }
            for ref in refs
        ]
        print(json.dumps(payload, indent=2))
        return 0

    if args.paths:
        for ref in refs:
            print(str(ref.path))
        return 0

    if not refs:
        print(f"No references found in {STORAGE_DIR_NAME}/.")
        return 0

    for ref in refs:
        print(f"{ref.name:<24} {_format_size(ref.size_bytes):>8}  {ref.path}")
    return 0


def run_rdclean(argv: list[str] | None = None) -> int:
    """Safely delete specific or all REFdeck-managed files inside `refds/`."""
    parser = argparse.ArgumentParser(
        prog="rdclean",
        description=f"Delete uploaded reference images inside {STORAGE_DIR_NAME}/.",
    )
    parser.add_argument(
        "filenames",
        nargs="*",
        help="Reference filename(s) inside refds/ to delete (e.g. ref1.png).",
    )
    parser.add_argument(
        "-a",
        "--all",
        action="store_true",
        help=f"Delete all REFdeck-managed images inside {STORAGE_DIR_NAME}/.",
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Skip confirmation prompt when using --all.",
    )
    parser.add_argument(
        "-d",
        "--directory",
        type=Path,
        default=None,
        help="Project directory (default: current directory).",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"REFdeck v{__version__}",
    )
    args = parser.parse_args(argv)

    if not args.all and not args.filenames:
        parser.print_help(sys.stderr)
        return 1

    try:
        storage = _open_existing_storage(args.directory)
    except StorageError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if storage is None:
        print(f"No {STORAGE_DIR_NAME}/ directory found.")
        return 0 if args.all else 1

    if args.all:
        refs = storage.list_references()
        if not refs:
            print(f"{STORAGE_DIR_NAME}/ is already empty.")
            return 0
        if not args.yes:
            if not sys.stdin.isatty():
                print(
                    "Refusing to delete all files without --yes in non-interactive mode.",
                    file=sys.stderr,
                )
                return 1
            answer = input(
                f"Delete {len(refs)} reference file(s) from {storage.storage_dir}? [y/N]: "
            ).strip().lower()
            if answer not in ("y", "yes"):
                print("Cancelled.")
                return 0
        deleted_count = 0
        for ref in refs:
            try:
                storage.delete_reference(ref.name)
                deleted_count += 1
            except StorageError as exc:
                print(f"Skipped {ref.name}: {exc}", file=sys.stderr)
        print(f"Deleted {deleted_count} reference file(s) from {STORAGE_DIR_NAME}/.")
        return 0

    exit_code = 0
    for name in args.filenames:
        try:
            deleted = storage.delete_reference(name)
            print(f"Deleted {deleted.relative_path}")
        except StorageError as exc:
            print(f"Error deleting {name}: {exc}", file=sys.stderr)
            exit_code = 1
    return exit_code


def run_rdconfig(argv: list[str] | None = None) -> int:
    """View or update persistent REFdeck settings."""
    parser = argparse.ArgumentParser(
        prog="rdconfig",
        description="View or modify persistent REFdeck settings.",
    )
    parser.add_argument(
        "action",
        nargs="?",
        default="show",
        choices=("show", "set", "reset"),
        help="Action: show (default), set <key> <value>, or reset.",
    )
    parser.add_argument("key", nargs="?", help="Setting name for 'set'.")
    parser.add_argument("value", nargs="?", help="New value for 'set'.")
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output configuration as JSON.",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"REFdeck v{__version__}",
    )
    args = parser.parse_args(argv)

    if args.action == "reset":
        settings = reset_user_settings()
        if args.json:
            print(json.dumps(settings, indent=2))
        else:
            print("REFdeck settings reset to defaults.")
        return 0

    if args.action == "set":
        if not args.key or args.value is None:
            print("Usage: rdconfig set <key> <value>", file=sys.stderr)
            print(f"Keys: {', '.join(sorted(DEFAULT_USER_SETTINGS))}", file=sys.stderr)
            return 1
        key = args.key.strip()
        if key not in DEFAULT_USER_SETTINGS:
            print(
                f"Unknown setting {key!r}. Valid keys: {', '.join(sorted(DEFAULT_USER_SETTINGS))}",
                file=sys.stderr,
            )
            return 1
        try:
            default_val = DEFAULT_USER_SETTINGS[key]
            parsed: Any
            if isinstance(default_val, bool):
                parsed = _parse_bool_str(args.value)
            else:
                parsed = int(args.value)
            settings = save_user_settings({key: parsed})
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(settings, indent=2))
        else:
            print(f"Updated {key} = {settings[key]}")
        return 0

    settings = load_user_settings()
    if args.json:
        print(json.dumps(settings, indent=2))
        return 0

    print("REFdeck configuration:")
    for key, val in settings.items():
        display_val = ("ON" if val else "OFF") if isinstance(val, bool) else val
        print(f"  {key:<24} {display_val}")
    return 0


def run_rdclip(argv: list[str] | None = None) -> int:
    """Copy uploaded reference path(s) from `refds/` to the system clipboard."""
    parser = argparse.ArgumentParser(
        prog="rdclip",
        description=f"Copy reference image path(s) from {STORAGE_DIR_NAME}/ to clipboard.",
    )
    parser.add_argument(
        "filenames",
        nargs="*",
        help="Specific reference filename(s) to copy (default: most recent upload).",
    )
    parser.add_argument(
        "-a",
        "--all",
        action="store_true",
        help=f"Copy all paths in {STORAGE_DIR_NAME}/.",
    )
    parser.add_argument(
        "-d",
        "--directory",
        type=Path,
        default=None,
        help="Project directory (default: current directory).",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"REFdeck v{__version__}",
    )
    args = parser.parse_args(argv)

    try:
        storage = _open_existing_storage(args.directory)
    except StorageError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if storage is None:
        print(f"No {STORAGE_DIR_NAME}/ directory found.", file=sys.stderr)
        return 1

    refs = storage.list_references()
    if not refs:
        print(f"No reference images in {STORAGE_DIR_NAME}/.", file=sys.stderr)
        return 1

    if args.all:
        selected = refs
    elif args.filenames:
        by_name = {ref.name: ref for ref in refs}
        selected = []
        for fname in args.filenames:
            if fname not in by_name:
                print(f"Error: {fname} not found in {STORAGE_DIR_NAME}/.", file=sys.stderr)
                return 1
            selected.append(by_name[fname])
    else:
        selected = [max(refs, key=lambda r: (r.modified_at, r.name))]

    payload = "\n".join(str(ref.path) for ref in selected)
    print(payload)
    clip = copy_text(payload)
    if clip.success:
        print(f"(Copied to clipboard via {clip.backend})")
    return 0


def rdlist_main() -> int:
    """Console entry point for `rdlist`."""
    return run_rdlist()


def rdclean_main() -> int:
    """Console entry point for `rdclean`."""
    return run_rdclean()


def rdconfig_main() -> int:
    """Console entry point for `rdconfig`."""
    return run_rdconfig()


def rdclip_main() -> int:
    """Console entry point for `rdclip`."""
    return run_rdclip()


if __name__ == "__main__":
    _DISPATCH = {
        "rdlist": run_rdlist,
        "rdclean": run_rdclean,
        "rdconfig": run_rdconfig,
        "rdclip": run_rdclip,
    }
    cmd = Path(sys.argv[0]).name
    args = sys.argv[1:]
    if args and args[0].startswith("--rdcmd="):
        cmd = args[0].split("=", 1)[1]
        args = args[1:]
    handler = _DISPATCH.get(cmd)
    if handler is None:
        print(f"Unknown command: {cmd}", file=sys.stderr)
        raise SystemExit(2)
    raise SystemExit(handler(args))
