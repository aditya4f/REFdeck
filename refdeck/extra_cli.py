"""Additional REFdeck utility commands: rdlist, rdclean, rdconfig, and rdclip."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from refdeck import __version__
from refdeck.clipboard import copy_text
from refdeck.commands_config import (
    ACTION_DESCRIPTIONS,
    ACTION_ORDER,
    CommandConfigError,
    install_command_shims,
    load_commands_config,
    render_shell_aliases,
)
from refdeck.config import (
    DEFAULT_USER_SETTINGS,
    STORAGE_DIR_NAME,
    load_user_settings,
    reset_user_settings,
    save_user_settings,
)
from refdeck.storage import StorageError, StorageManager


def _configured_prog(action: str, fallback: str) -> str:
    try:
        return load_commands_config().get_command(action)
    except CommandConfigError:
        return fallback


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
        prog=_configured_prog("list", "rdlist"),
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
        prog=_configured_prog("clean", "rdclean"),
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
    """View or update persistent REFdeck settings and CLI commands."""
    prog_name = _configured_prog("config", "rdconfig")
    parser = argparse.ArgumentParser(
        prog=prog_name,
        description="View or modify persistent REFdeck settings and command aliases.",
    )
    parser.add_argument(
        "action",
        nargs="?",
        default="show",
        choices=("show", "set", "reset", "commands"),
        help="Action: show (default), set <key> <value>, reset, or commands.",
    )
    parser.add_argument("key", nargs="?", help="Setting name for 'set'.")
    parser.add_argument("value", nargs="?", help="New value for 'set'.")
    parser.add_argument(
        "--install",
        action="store_true",
        help="With 'commands': validate commands.toml and write executable wrappers into bin dir.",
    )
    parser.add_argument(
        "--bin-dir",
        type=Path,
        default=None,
        help="Target bin directory for 'commands --install'.",
    )
    parser.add_argument(
        "--shell",
        default=None,
        help="With 'commands': print shell aliases for bash, zsh, termux, powershell, or cmd.",
    )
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

    if args.action == "commands":
        try:
            cmd_cfg = load_commands_config()
            if args.shell:
                print(render_shell_aliases(args.shell, cmd_cfg))
                return 0
            if args.install:
                repo_root = Path(__file__).resolve().parent.parent
                editable_repo = repo_root if (repo_root / "pyproject.toml").is_file() else None
                bin_dir, written = install_command_shims(
                    args.bin_dir, cmd_cfg, repo_dir=editable_repo
                )
                if args.json:
                    print(
                        json.dumps(
                            {
                                "bin_dir": str(bin_dir),
                                "commands": [str(p) for p in written],
                                "config": cmd_cfg.to_dict(),
                            },
                            indent=2,
                        )
                    )
                else:
                    names = ", ".join(p.name for p in written)
                    print(f"Installed REFdeck commands in {bin_dir}: {names}")
                return 0
        except CommandConfigError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

        if args.json:
            print(json.dumps(cmd_cfg.to_dict(), indent=2))
            return 0

        source_label = str(cmd_cfg.source_path) if cmd_cfg.source_path else "built-in defaults"
        print(f"REFdeck commands (source: {source_label}):")
        for action in ACTION_ORDER:
            cmd_name = cmd_cfg.get_command(action)
            aliases = cmd_cfg.aliases.get(action, [])
            alias_note = f"  aliases: {', '.join(aliases)}" if aliases else ""
            desc = ACTION_DESCRIPTIONS.get(action, "")
            print(f"  {action:<8} -> {cmd_name:<16} {desc}{alias_note}")
        return 0

    if args.action == "reset":
        settings = reset_user_settings()
        if args.json:
            print(json.dumps(settings, indent=2))
        else:
            print("REFdeck settings reset to defaults.")
        return 0

    if args.action == "set":
        if not args.key or args.value is None:
            print(f"Usage: {prog_name} set <key> <value>", file=sys.stderr)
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
        prog=_configured_prog("clip", "rdclip"),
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


def dispatch_named_command(action: str, argv: list[str] | None = None) -> int:
    """Run one of the utility commands (`list`, `clean`, `config`, `clip`) by action name."""
    handlers = {
        "list": run_rdlist,
        "rdlist": run_rdlist,
        "clean": run_rdclean,
        "rdclean": run_rdclean,
        "config": run_rdconfig,
        "rdconfig": run_rdconfig,
        "clip": run_rdclip,
        "rdclip": run_rdclip,
    }
    handler = handlers.get(action)
    if handler is None:
        print(f"Unknown command: {action}", file=sys.stderr)
        return 2
    return handler(argv)


def rdlist_main(argv: list[str] | None = None) -> int:
    """Console entry point for list utility."""
    return run_rdlist(argv)


def rdclean_main(argv: list[str] | None = None) -> int:
    """Console entry point for clean utility."""
    return run_rdclean(argv)


def rdconfig_main(argv: list[str] | None = None) -> int:
    """Console entry point for config utility."""
    return run_rdconfig(argv)


def rdclip_main(argv: list[str] | None = None) -> int:
    """Console entry point for clip utility."""
    return run_rdclip(argv)


if __name__ == "__main__":
    cmd = Path(sys.argv[0]).name
    args = sys.argv[1:]
    if args and args[0].startswith("--rdcmd="):
        cmd = args[0].split("=", 1)[1]
        args = args[1:]
    raise SystemExit(dispatch_named_command(cmd, args))
