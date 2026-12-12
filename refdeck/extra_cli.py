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
    get_settings_path,
    load_user_settings,
    reset_user_settings,
    save_user_settings,
)
from refdeck.storage import StorageError, StorageManager, StorageUnavailableError
from refdeck.term import (
    TerminalStyle,
    emit_lines,
    format_bytes,
    print_error,
    print_status,
    print_unexpected_error,
    terminal_width,
)


def _configured_prog(action: str, fallback: str) -> str:
    try:
        return load_commands_config().get_command(action)
    except CommandConfigError:
        return fallback


def _parse_bool_str(raw: str) -> bool:
    """Parse flexible boolean text values (ON/OFF, true/false, 1/0)."""
    norm = raw.strip().lower()
    if norm in ("on", "true", "1", "yes"):
        return True
    if norm in ("off", "false", "0", "no"):
        return False
    raise ValueError(f"invalid boolean '{raw}' (use ON or OFF)")


def _open_existing_storage(directory: Path | None) -> StorageManager | None:
    """Open StorageManager only if `refds/` already exists in directory."""
    target = (directory if directory is not None else Path.cwd()).resolve()
    storage_path = target / STORAGE_DIR_NAME
    if not storage_path.exists() and not storage_path.is_symlink():
        return None
    return StorageManager(project_dir=target)


def run_rdlist(argv: list[str] | None = None) -> int:
    """List uploaded references inside the project's `refds/` folder."""
    prog_name = _configured_prog("list", "rdlist")
    parser = argparse.ArgumentParser(
        prog=prog_name,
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
        "-v",
        "--verbose",
        action="store_true",
        help="Show extra directory details and diagnostics on errors.",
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
    except StorageUnavailableError as exc:
        print_error(str(exc), hint="verify directory exists and check permissions")
        return 1
    except StorageError as exc:
        print_error(str(exc))
        return 1
    except Exception as exc:
        print_unexpected_error(exc, verbose=bool(args.verbose))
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

    style = TerminalStyle(sys.stdout)
    if not refs:
        lines = [f"No references found in {STORAGE_DIR_NAME}/."]
        if args.verbose:
            serve_cmd = _configured_prog("serve", "refdeck")
            lines.append(f"{style.dim('hint:')} run '{serve_cmd}' inside your project to upload images")
        emit_lines(lines)
        return 0

    cols = terminal_width()
    heading = style.bold(f"REFdeck references ({len(refs)})")
    lines = [heading, ""]
    if args.verbose and storage is not None:
        lines.append(f"  {style.dim('Storage')}  {storage.storage_dir}/")
        lines.append("")

    for ref in refs:
        size_str = format_bytes(ref.size_bytes)
        path_str = str(ref.path)
        if cols < 72 or len(ref.name) + len(path_str) + 14 > cols:
            lines.append(f"  {style.bold(ref.name)}  {style.dim(f'({size_str})')}")
            lines.append(f"    {style.dim(path_str)}")
        else:
            lines.append(
                f"  {style.bold(ref.name.ljust(22))}  {style.dim(size_str.rjust(8))}  {path_str}"
            )
    emit_lines(lines)
    return 0


def run_rdclean(argv: list[str] | None = None) -> int:
    """Safely delete specific or all REFdeck-managed files inside `refds/`."""
    prog_name = _configured_prog("clean", "rdclean")
    parser = argparse.ArgumentParser(
        prog=prog_name,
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
        "-v",
        "--verbose",
        action="store_true",
        help="Show full error diagnostics when an unexpected failure occurs.",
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
    except StorageUnavailableError as exc:
        print_error(str(exc), hint="verify folder permissions on the project directory")
        return 1
    except StorageError as exc:
        print_error(str(exc))
        return 1
    except Exception as exc:
        print_unexpected_error(exc, verbose=bool(args.verbose))
        return 1

    if storage is None:
        if args.all:
            emit_lines([f"No {STORAGE_DIR_NAME}/ directory found."])
            return 0
        serve_cmd = _configured_prog("serve", "refdeck")
        print_error(
            f"no {STORAGE_DIR_NAME}/ directory found",
            hint=f"run '{serve_cmd}' in this directory first or check --directory",
        )
        return 1

    try:
        if args.all:
            refs = storage.list_references()
            if not refs:
                emit_lines([f"{STORAGE_DIR_NAME}/ is already empty."])
                return 0
            if not args.yes:
                if not sys.stdin.isatty():
                    print_error(
                        "refusing to delete all references without confirmation",
                        hint=f"pass '--yes' (`{prog_name} --all --yes`) in non-interactive shells",
                    )
                    return 1
                answer = input(
                    f"Delete {len(refs)} reference file(s) from {storage.storage_dir}? [y/N]: "
                ).strip().lower()
                if answer not in ("y", "yes"):
                    emit_lines(["Cancelled."])
                    return 0
            deleted_count = 0
            for ref in refs:
                try:
                    storage.delete_reference(ref.name)
                    deleted_count += 1
                except StorageError as exc:
                    print_status("warn", f"skipped {ref.name}: {exc}")
            print_status("ok", f"deleted {deleted_count} reference file(s) from {STORAGE_DIR_NAME}/")
            return 0

        exit_code = 0
        style = TerminalStyle(sys.stdout)
        for name in args.filenames:
            try:
                deleted = storage.delete_reference(name)
                emit_lines([f"  {style.green('deleted')}  {deleted.relative_path}"])
            except StorageError as exc:
                print_error(f"{name}: {exc}")
                exit_code = 1
        return exit_code
    except Exception as exc:
        print_unexpected_error(exc, verbose=bool(args.verbose))
        return 1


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
        "-v",
        "--verbose",
        action="store_true",
        help="Show configuration file paths and detailed diagnostics.",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"REFdeck v{__version__}",
    )
    args = parser.parse_args(argv)

    try:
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
                        print_status("ok", f"installed {len(written)} REFdeck command(s) in {bin_dir}: {names}")
                    return 0
            except CommandConfigError as exc:
                print_error(str(exc), hint="edit commands.toml and verify valid, unique command names")
                return 1

            if args.json:
                print(json.dumps(cmd_cfg.to_dict(), indent=2))
                return 0

            style = TerminalStyle(sys.stdout)
            cols = terminal_width()
            source_label = str(cmd_cfg.source_path) if cmd_cfg.source_path else "built-in defaults"
            lines = [
                style.bold("REFdeck commands"),
                "",
                f"  {style.dim('Source')}  {source_label}",
                "",
            ]
            for action in ACTION_ORDER:
                cmd_name = cmd_cfg.get_command(action)
                aliases = cmd_cfg.aliases.get(action, [])
                alias_note = f"  {style.dim('aliases: ' + ', '.join(aliases))}" if aliases else ""
                desc = ACTION_DESCRIPTIONS.get(action, "")
                if cols < 64:
                    lines.append(f"  {style.bold(cmd_name)} {style.dim('(' + action + ')')}{alias_note}")
                    lines.append(f"    {style.dim(desc)}")
                else:
                    lines.append(
                        f"  {style.dim(action.ljust(7))}  {style.bold(cmd_name.ljust(15))}  {desc}{alias_note}"
                    )
            emit_lines(lines)
            return 0

        if args.action == "reset":
            settings = reset_user_settings()
            if args.json:
                print(json.dumps(settings, indent=2))
            else:
                hint = f"settings file: {get_settings_path()}" if args.verbose else None
                print_status("ok", "settings reset to defaults", hint=hint)
            return 0

        if args.action == "set":
            if not args.key or args.value is None:
                print_error(
                    f"missing setting key or value for '{prog_name} set'",
                    hint=f"usage: {prog_name} set <key> <value> (keys: {', '.join(sorted(DEFAULT_USER_SETTINGS))})",
                )
                return 1
            key = args.key.strip()
            if key not in DEFAULT_USER_SETTINGS:
                print_error(
                    f"unknown setting '{key}'",
                    hint=f"valid keys: {', '.join(sorted(DEFAULT_USER_SETTINGS))}",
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
                print_error(str(exc), hint=f"inspect valid options with '{prog_name}'")
                return 1
            if args.json:
                print(json.dumps(settings, indent=2))
            else:
                val = settings[key]
                display_val = ("ON" if val else "OFF") if isinstance(val, bool) else val
                print_status("ok", f"updated {key} = {display_val}")
            return 0

        settings = load_user_settings()
        if args.json:
            print(json.dumps(settings, indent=2))
            return 0

        style = TerminalStyle(sys.stdout)
        lines = [style.bold("REFdeck configuration"), ""]
        if args.verbose:
            lines.append(f"  {style.dim('File')}  {get_settings_path()}")
            lines.append("")
        for key, val in settings.items():
            if isinstance(val, bool):
                rendered = style.green("ON") if val else style.yellow("OFF")
            else:
                rendered = str(val)
            lines.append(f"  {style.dim(key.ljust(22))}  {rendered}")
        emit_lines(lines)
        return 0
    except Exception as exc:
        print_unexpected_error(exc, verbose=bool(args.verbose))
        return 1


def run_rdclip(argv: list[str] | None = None) -> int:
    """Copy uploaded reference path(s) from `refds/` to the system clipboard."""
    prog_name = _configured_prog("clip", "rdclip")
    parser = argparse.ArgumentParser(
        prog=prog_name,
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
        "-v",
        "--verbose",
        action="store_true",
        help="Show detailed clipboard error messages if copying fails.",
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
    except StorageUnavailableError as exc:
        print_error(str(exc), hint="verify folder permissions on the project directory")
        return 1
    except StorageError as exc:
        print_error(str(exc))
        return 1
    except Exception as exc:
        print_unexpected_error(exc, verbose=bool(args.verbose))
        return 1

    if storage is None:
        serve_cmd = _configured_prog("serve", "refdeck")
        print_error(
            f"no {STORAGE_DIR_NAME}/ directory found",
            hint=f"run '{serve_cmd}' in this directory to upload reference images",
        )
        return 1

    try:
        refs = storage.list_references()
        if not refs:
            print_error(f"no reference images found in {STORAGE_DIR_NAME}/")
            return 1

        if args.all:
            selected = refs
        elif args.filenames:
            by_name = {ref.name: ref for ref in refs}
            selected = []
            for fname in args.filenames:
                if fname not in by_name:
                    print_error(
                        f"'{fname}' not found in {STORAGE_DIR_NAME}/",
                        hint=f"run '{_configured_prog('list', 'rdlist')}' to inspect available files",
                    )
                    return 1
                selected.append(by_name[fname])
        else:
            selected = [max(refs, key=lambda r: (r.modified_at, r.name))]

        payload = "\n".join(str(ref.path) for ref in selected)
        emit_lines([payload])
        clip = copy_text(payload)
        if clip.success:
            print_status(
                "ok",
                f"copied {len(selected)} path{'s' if len(selected) != 1 else ''} via {clip.backend}",
                stream=sys.stderr,
            )
        else:
            detail = f" ({clip.error})" if args.verbose and clip.error else ""
            print_status(
                "warn",
                f"clipboard utility unavailable{detail}; path printed above",
                stream=sys.stderr,
            )
        return 0
    except Exception as exc:
        print_unexpected_error(exc, verbose=bool(args.verbose))
        return 1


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
        print_error(f"unknown command '{action}'")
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
