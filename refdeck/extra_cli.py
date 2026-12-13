"""Shared CLI utility handlers for list, clean, config, and clip."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
import time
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
    ACTIVE_SESSION_TEMP_MIN_AGE_SECONDS,
    DEFAULT_USER_SETTINGS,
    PREVIEWABLE_IMAGE_FORMATS,
    STORAGE_DIR_NAME,
    get_settings_path,
    load_user_settings,
    reset_user_settings,
    save_user_settings,
    validate_storage_dir_name,
)
from refdeck.session import get_active_session
from refdeck.storage import (
    ReferenceFile,
    StorageError,
    StorageManager,
    StorageUnavailableError,
    validate_group_name,
)
from refdeck.term import (
    TerminalStyle,
    emit_lines,
    format_bytes,
    print_error,
    print_status,
    print_unexpected_error,
    terminal_width,
)

_DURATION_RE = re.compile(r"^([1-9][0-9]*)\s*([smhdw])$", re.IGNORECASE)
_DURATION_MULTIPLIERS = {
    "s": 1,
    "m": 60,
    "h": 3600,
    "d": 86400,
    "w": 604800,
}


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


def parse_duration_seconds(raw: str) -> int:
    """Parse human durations like '30m', '24h', '7d', '2w' into positive seconds."""
    match = _DURATION_RE.fullmatch(raw.strip())
    if match is None:
        raise ValueError(
            f"invalid duration '{raw}' (examples: 30m, 24h, 7d, 2w)"
        )
    amount = int(match.group(1))
    unit = match.group(2).lower()
    return amount * _DURATION_MULTIPLIERS[unit]


def resolve_storage_name(override: str | None = None) -> str:
    """Return validated storage directory name from CLI override or user settings."""
    if override is not None:
        return validate_storage_dir_name(override)
    return str(load_user_settings().get("storage_dir", STORAGE_DIR_NAME))


def _open_existing_storage(
    directory: Path | None,
    storage_name: str | None = None,
    *,
    read_only: bool = False,
) -> StorageManager | None:
    """Open StorageManager only if storage directory already exists in directory.

    `read_only=True` (list/clip) avoids write probes and temp sweeps so inspection
    works on read-only folders and never mutates storage.
    """
    resolved_name = resolve_storage_name(storage_name)
    target = (directory if directory is not None else Path.cwd()).resolve()
    storage_path = target / resolved_name
    if not storage_path.exists() and not storage_path.is_symlink():
        return None
    return StorageManager(project_dir=target, storage_dir_name=resolved_name, read_only=read_only)


def _explicit_temp_clean_age(storage: StorageManager) -> int:
    """Return the minimum temp-file age for explicit cleanup.

    With no server running every temp file is an orphan (age 0). If a REFdeck
    server is active for this project, recently written temp files may belong to
    an in-flight upload, so only stale ones are removed.
    """
    try:
        active = get_active_session(storage.project_dir, cleanup_stale=False)
    except Exception:
        active = None
    return ACTIVE_SESSION_TEMP_MIN_AGE_SECONDS if active is not None else 0


def format_reference_copy_value(ref: ReferenceFile, fmt_mode: str = "abs") -> str:
    """Format a reference path as absolute, project-relative, or Markdown snippet."""
    if fmt_mode == "rel":
        return ref.relative_path
    if fmt_mode == "md":
        stem = Path(ref.name).stem
        if ref.fmt in PREVIEWABLE_IMAGE_FORMATS:
            return f"![{stem}]({ref.relative_path})"
        return f"[{ref.name}]({ref.relative_path})"
    return str(ref.path)


def run_rdlist(argv: list[str] | None = None) -> int:
    """List saved references inside the project's storage directory."""
    prog_name = _configured_prog("list", "rdlist")
    parser = argparse.ArgumentParser(
        prog=prog_name,
        description="List stored references in the project's REFdeck storage directory.",
    )
    parser.add_argument(
        "-d",
        "--directory",
        type=Path,
        default=None,
        help="Project directory (default: current directory).",
    )
    parser.add_argument(
        "-s",
        "--storage",
        default=None,
        help="Storage directory name override (default: configured setting).",
    )
    parser.add_argument(
        "-g",
        "--group",
        default=None,
        help="Filter by logical reference group name (use 'default' for root folder).",
    )
    parser.add_argument(
        "-q",
        "--search",
        default="",
        help="Filter references matching substring in name, group, or format.",
    )
    parser.add_argument(
        "--sort",
        default="default",
        choices=("default", "newest", "oldest", "name"),
        help="Sort order (default, newest, oldest, name).",
    )
    parser.add_argument(
        "--paths",
        action="store_true",
        help="Print only absolute file paths, one per line.",
    )
    parser.add_argument(
        "--relative",
        action="store_true",
        help="Print only project-relative paths, one per line.",
    )
    parser.add_argument(
        "--markdown",
        action="store_true",
        help="Print only Markdown reference links, one per line.",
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
        help="Show extra storage details and full diagnostics on errors.",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"REFdeck v{__version__}",
    )
    args = parser.parse_args(argv)

    try:
        storage_name = resolve_storage_name(args.storage)
        storage = _open_existing_storage(args.directory, storage_name, read_only=True)
        refs = (
            storage.list_references(
                group=args.group,
                query=args.search,
                sort_by=args.sort,
            )
            if storage is not None
            else []
        )
    except ValueError as exc:
        print_error(str(exc))
        return 1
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
                "ref_key": ref.ref_key,
                "group": ref.group,
                "format": ref.fmt,
                "relative_path": ref.relative_path,
                "path": str(ref.path),
                "markdown": format_reference_copy_value(ref, "md"),
                "size_bytes": ref.size_bytes,
                "modified_at": ref.modified_at,
            }
            for ref in refs
        ]
        print(json.dumps(payload, indent=2))
        return 0

    if args.paths or args.relative or args.markdown:
        mode = "md" if args.markdown else ("rel" if args.relative else "abs")
        for ref in refs:
            print(format_reference_copy_value(ref, mode))
        return 0

    style = TerminalStyle(sys.stdout)
    if not refs:
        lines = [f"No references found in {storage_name}/."]
        if args.verbose:
            serve_cmd = _configured_prog("serve", "refdeck")
            lines.append(f"{style.dim('hint:')} run '{serve_cmd}' inside your project to upload files")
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
        fmt_tag = ref.fmt or "-"
        label = ref.ref_key
        path_str = str(ref.path)
        if cols < 76 or len(label) + len(path_str) + 22 > cols:
            lines.append(f"  {style.bold(label)}  {style.dim(f'[{fmt_tag}] ({size_str})')}")
            lines.append(f"    {style.dim(path_str)}")
        else:
            lines.append(
                f"  {style.bold(label.ljust(24))}  {style.dim(fmt_tag.ljust(4))}  {style.dim(size_str.rjust(8))}  {path_str}"
            )
    emit_lines(lines)
    return 0


def run_rdclean(argv: list[str] | None = None) -> int:
    """Safely delete selected, aged, temporary, or all REFdeck-managed files."""
    prog_name = _configured_prog("clean", "rdclean")
    parser = argparse.ArgumentParser(
        prog=prog_name,
        description="Safely delete stored references or abandoned temp files.",
    )
    parser.add_argument(
        "filenames",
        nargs="*",
        help="Reference identifier(s) to delete (e.g. ref1.png or ui/ref1.png).",
    )
    parser.add_argument(
        "-a",
        "--all",
        action="store_true",
        help="Delete all managed references (or within --group if provided).",
    )
    parser.add_argument(
        "--older-than",
        default=None,
        help="Delete references older than duration (e.g. 30m, 24h, 7d).",
    )
    parser.add_argument(
        "--temps",
        action="store_true",
        help="Clean abandoned temporary upload fragments safely.",
    )
    parser.add_argument(
        "-g",
        "--group",
        default=None,
        help="Scope --all or --older-than cleanup to a specific group.",
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Skip interactive confirmation prompt for bulk deletions.",
    )
    parser.add_argument(
        "-d",
        "--directory",
        type=Path,
        default=None,
        help="Project directory (default: current directory).",
    )
    parser.add_argument(
        "-s",
        "--storage",
        default=None,
        help="Storage directory name override (default: configured setting).",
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

    if not args.all and not args.filenames and not args.older_than and not args.temps:
        parser.print_help(sys.stderr)
        return 1

    try:
        storage_name = resolve_storage_name(args.storage)
        storage = _open_existing_storage(args.directory, storage_name)
    except ValueError as exc:
        print_error(str(exc))
        return 1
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
        if args.all or args.temps or args.older_than:
            emit_lines([f"No {storage_name}/ directory found."])
            return 0
        serve_cmd = _configured_prog("serve", "refdeck")
        print_error(
            f"no {storage_name}/ directory found",
            hint=f"run '{serve_cmd}' in this directory first or check --directory",
        )
        return 1

    try:
        if args.temps and not args.all and not args.filenames and not args.older_than:
            temp_age = _explicit_temp_clean_age(storage)
            removed = storage.cleanup_abandoned_temp_files(temp_age)
            hint = (
                f"a REFdeck server is running here; temp files newer than "
                f"{temp_age // 60} min were kept to protect in-flight uploads"
                if temp_age
                else None
            )
            print_status(
                "ok", f"removed {removed} temporary upload file(s) from {storage_name}/", hint=hint
            )
            return 0

        if args.older_than:
            try:
                max_age = parse_duration_seconds(args.older_than)
            except ValueError as exc:
                print_error(str(exc))
                return 1
            cutoff = time.time() - max_age
            refs = storage.list_references(group=args.group)
            targets = [ref for ref in refs if ref.modified_at <= cutoff]
            if not targets:
                emit_lines([f"No references older than {args.older_than} found in {storage_name}/."])
                return 0
            if not args.yes:
                if not sys.stdin.isatty():
                    print_error(
                        "confirmation required before bulk deletion",
                        hint=f"pass '--yes' (`{prog_name} --older-than {args.older_than} --yes`)",
                    )
                    return 1
                answer = input(
                    f"Delete {len(targets)} reference file(s) older than {args.older_than}? [y/N]: "
                ).strip().lower()
                if answer not in ("y", "yes"):
                    emit_lines(["Cancelled."])
                    return 0
            deleted_count = 0
            for ref in targets:
                try:
                    storage.delete_reference(ref.ref_key)
                    deleted_count += 1
                except StorageError as exc:
                    print_status("warn", f"skipped {ref.ref_key}: {exc}")
            if args.temps:
                storage.cleanup_abandoned_temp_files(_explicit_temp_clean_age(storage))
            print_status("ok", f"deleted {deleted_count} reference file(s) older than {args.older_than}")
            return 0

        if args.all:
            refs = storage.list_references(group=args.group)
            if not refs:
                if args.temps:
                    removed = storage.cleanup_abandoned_temp_files(_explicit_temp_clean_age(storage))
                    print_status("ok", f"removed {removed} temporary file(s); {storage_name}/ is empty")
                    return 0
                emit_lines([f"{storage_name}/ is already empty."])
                return 0
            if not args.yes:
                if not sys.stdin.isatty():
                    print_error(
                        "refusing to delete all references without confirmation",
                        hint=f"pass '--yes' (`{prog_name} --all --yes`) in non-interactive shells",
                    )
                    return 1
                scope_label = f"{storage_name}/{validate_group_name(args.group)}" if args.group else str(storage.storage_dir)
                answer = input(
                    f"Delete {len(refs)} reference file(s) from {scope_label}? [y/N]: "
                ).strip().lower()
                if answer not in ("y", "yes"):
                    emit_lines(["Cancelled."])
                    return 0
            deleted_count = 0
            for ref in refs:
                try:
                    storage.delete_reference(ref.ref_key)
                    deleted_count += 1
                except StorageError as exc:
                    print_status("warn", f"skipped {ref.ref_key}: {exc}")
            if args.temps:
                storage.cleanup_abandoned_temp_files(_explicit_temp_clean_age(storage))
            print_status("ok", f"deleted {deleted_count} reference file(s) from {storage_name}/")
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
        if args.temps:
            storage.cleanup_abandoned_temp_files(_explicit_temp_clean_age(storage))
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
                elif isinstance(default_val, int):
                    parsed = int(args.value)
                else:
                    parsed = str(args.value)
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
    """Copy uploaded reference path(s) or Markdown links to the system clipboard."""
    prog_name = _configured_prog("clip", "rdclip")
    parser = argparse.ArgumentParser(
        prog=prog_name,
        description="Copy reference absolute paths, relative paths, or Markdown references.",
    )
    parser.add_argument(
        "filenames",
        nargs="*",
        help="Specific reference name or group/name to copy (default: most recent).",
    )
    parser.add_argument(
        "-a",
        "--all",
        action="store_true",
        help="Copy all paths in storage.",
    )
    parser.add_argument(
        "-g",
        "--group",
        default=None,
        help="Filter by logical group name.",
    )
    parser.add_argument(
        "--format",
        default="abs",
        choices=("abs", "rel", "md"),
        help="Output format: abs (absolute path), rel (project-relative), md (Markdown).",
    )
    parser.add_argument(
        "--relative",
        action="store_true",
        help="Shortcut for --format rel.",
    )
    parser.add_argument(
        "--markdown",
        action="store_true",
        help="Shortcut for --format md.",
    )
    parser.add_argument(
        "-d",
        "--directory",
        type=Path,
        default=None,
        help="Project directory (default: current directory).",
    )
    parser.add_argument(
        "-s",
        "--storage",
        default=None,
        help="Storage directory name override (default: configured setting).",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Show detailed clipboard diagnostics if copying fails.",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"REFdeck v{__version__}",
    )
    args = parser.parse_args(argv)

    fmt_mode = "md" if args.markdown else ("rel" if args.relative else args.format)

    try:
        storage_name = resolve_storage_name(args.storage)
        storage = _open_existing_storage(args.directory, storage_name, read_only=True)
    except ValueError as exc:
        print_error(str(exc))
        return 1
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
            f"no {storage_name}/ directory found",
            hint=f"run '{serve_cmd}' in this directory to upload references",
        )
        return 1

    try:
        refs = storage.list_references(group=args.group)
        if not refs:
            print_error(f"no reference files found in {storage_name}/")
            return 1

        if args.all:
            selected = refs
        elif args.filenames:
            by_key = {ref.ref_key: ref for ref in refs}
            selected = []
            for fname in args.filenames:
                if fname in by_key:
                    selected.append(by_key[fname])
                    continue
                matches = [ref for ref in refs if ref.name == fname]
                if len(matches) == 1:
                    selected.append(matches[0])
                elif len(matches) > 1:
                    keys = ", ".join(m.ref_key for m in matches)
                    print_error(
                        f"'{fname}' matches multiple groups: {keys}",
                        hint="specify group/filename (for example ui/ref1.png)",
                    )
                    return 1
                else:
                    print_error(
                        f"'{fname}' not found in {storage_name}/",
                        hint=f"run '{_configured_prog('list', 'rdlist')}' to inspect available files",
                    )
                    return 1
        else:
            selected = [max(refs, key=lambda r: (r.modified_at, r.name))]

        payload = "\n".join(format_reference_copy_value(ref, fmt_mode) for ref in selected)
        emit_lines([payload])
        clip = copy_text(payload)
        if clip.success:
            print_status(
                "ok",
                f"copied {len(selected)} item{'s' if len(selected) != 1 else ''} ({fmt_mode}) via {clip.backend}",
                stream=sys.stderr,
            )
        else:
            detail = f" ({clip.error})" if args.verbose and clip.error else ""
            print_status(
                "warn",
                f"clipboard utility unavailable{detail}; value printed above",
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
