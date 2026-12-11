"""CLI command `rdrename` for toggling REFdeck smart filename renaming ON or OFF."""

from __future__ import annotations

import argparse
import sys

from refdeck import __version__
from refdeck.config import get_rename_enabled, set_rename_enabled


def build_parser() -> argparse.ArgumentParser:
    """Create the argument parser for `rdrename`."""
    parser = argparse.ArgumentParser(
        prog="rdrename",
        description="Toggle smart image renaming ON or OFF (e.g. `rdrename ON` or `rdrename OFF`).",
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
    parser = build_parser()
    args = parser.parse_args(argv)
    mode = args.mode

    if mode is None or mode.strip().lower() == "status":
        current = "ON" if get_rename_enabled() else "OFF"
        print(f"REFdeck rename is currently {current}.")
        print("Usage: rdrename ON | OFF")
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


def main() -> int:
    """Console script entry point for `rdrename`."""
    return run_rdrename()


if __name__ == "__main__":
    raise SystemExit(main())
