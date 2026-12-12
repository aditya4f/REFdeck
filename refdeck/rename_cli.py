"""CLI command for toggling REFdeck smart filename renaming ON or OFF."""

from __future__ import annotations

import argparse
import sys

from refdeck import __version__
from refdeck.commands_config import CommandConfigError, load_commands_config
from refdeck.config import get_rename_enabled, get_settings_path, set_rename_enabled
from refdeck.term import (
    TerminalStyle,
    emit_lines,
    print_error,
    print_status,
    print_unexpected_error,
)


def _configured_prog() -> str:
    try:
        return load_commands_config().get_command("rename")
    except CommandConfigError:
        return "rdrename"


def build_parser(prog: str | None = None) -> argparse.ArgumentParser:
    """Create the argument parser for `rdrename`."""
    cmd_name = prog or _configured_prog()
    parser = argparse.ArgumentParser(
        prog=cmd_name,
        description=f"Toggle smart image renaming ON or OFF (e.g. `{cmd_name} ON` or `{cmd_name} OFF`).",
    )
    parser.add_argument(
        "mode",
        nargs="?",
        help="Set rename mode to ON or OFF (omit to inspect current setting).",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Show configuration path and detailed errors.",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"REFdeck v{__version__}",
    )
    return parser


def _run_rdrename_impl(args: argparse.Namespace, cmd_name: str) -> int:
    mode = args.mode
    style = TerminalStyle(sys.stdout)

    if mode is None or mode.strip().lower() == "status":
        enabled = get_rename_enabled()
        state_badge = style.green("ON") if enabled else style.yellow("OFF")
        opposite = "OFF" if enabled else "ON"
        lines = [
            f"{style.bold('REFdeck rename mode')}: {state_badge}",
            "",
        ]
        if enabled:
            lines.append("  Meaningful filenames (for example desktop_ui.png) are preserved.")
            lines.append("  Generic or random filenames become refN.ext.")
        else:
            lines.append("  All sanitized original filenames are preserved.")
        if args.verbose:
            lines.append("")
            lines.append(f"  {style.dim('Settings')}  {get_settings_path()}")
        lines.append("")
        lines.append(f"{style.dim('hint:')} run '{cmd_name} {opposite}' to switch")
        emit_lines(lines)
        return 0

    normalized = mode.strip().upper()
    if normalized == "ON":
        settings_path = set_rename_enabled(True)
        hint = f"settings saved to {settings_path}" if args.verbose else None
        print_status(
            "ok",
            "smart rename set to ON (generic filenames -> refN.ext; meaningful names kept)",
            hint=hint,
        )
        return 0

    if normalized == "OFF":
        settings_path = set_rename_enabled(False)
        hint = f"settings saved to {settings_path}" if args.verbose else None
        print_status(
            "ok",
            "smart rename set to OFF (all sanitized filenames kept)",
            hint=hint,
        )
        return 0

    print_error(
        f"invalid value '{mode}'",
        hint=f"expected '{cmd_name} ON', '{cmd_name} OFF', or '{cmd_name}' to check status",
    )
    return 1


def run_rdrename(argv: list[str] | None = None) -> int:
    """Execute `rdrename` CLI and return exit code."""
    cmd_name = _configured_prog()
    parser = build_parser(prog=cmd_name)
    args = parser.parse_args(argv)
    try:
        return _run_rdrename_impl(args, cmd_name)
    except Exception as exc:
        print_unexpected_error(exc, verbose=bool(getattr(args, "verbose", False)))
        return 1


def main(argv: list[str] | None = None) -> int:
    """Console script entry point for `rdrename`."""
    return run_rdrename(argv)


if __name__ == "__main__":
    raise SystemExit(main())
