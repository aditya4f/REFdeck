"""CLI command `rdrename` for toggling REFdeck smart filename renaming ON or OFF."""

from __future__ import annotations

import argparse
import sys

from refdeck import __version__
from refdeck.commands_config import CommandConfigError, load_commands_config
from refdeck.config import get_rename_enabled, set_rename_enabled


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
        "-V",
        "--version",
        action="version",
        version=f"REFdeck v{__version__}",
    )
    return parser


def run_rdrename(argv: list[str] | None = None) -> int:
    """Execute `rdrename` CLI and return exit code."""
    cmd_name = _configured_prog()
    parser = build_parser(prog=cmd_name)
    args = parser.parse_args(argv)
    mode = args.mode

    if mode is None or mode.strip().lower() == "status":
        current = "ON" if get_rename_enabled() else "OFF"
        print(f"REFdeck rename is currently {current}.")
        print(f"Usage: {cmd_name} ON | OFF")
        return 0

    normalized = mode.strip().upper()
    if normalized == "ON":
        set_rename_enabled(True)
        print(
            "REFdeck rename: ON "
            "(random/generic filenames become refN.ext; meaningful names are preserved)"
        )
        return 0

    if normalized == "OFF":
        set_rename_enabled(False)
        print("REFdeck rename: OFF (all uploaded filenames are preserved)")
        return 0

    print(
        f"Error: Invalid value '{mode}'. Expected 'ON' or 'OFF'.",
        file=sys.stderr,
    )
    return 1


def main(argv: list[str] | None = None) -> int:
    """Console script entry point for `rdrename`."""
    return run_rdrename(argv)


if __name__ == "__main__":
    raise SystemExit(main())
