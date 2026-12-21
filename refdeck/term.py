"""Lightweight terminal styling, width-aware formatting, and structured CLI output."""

from __future__ import annotations

import os
import shutil
import sys
import threading
import traceback
from typing import TextIO

_RESET = "\x1b[0m"
_BOLD = "\x1b[1m"
_DIM = "\x1b[2m"
_RED = "\x1b[31m"
_GREEN = "\x1b[32m"
_YELLOW = "\x1b[33m"
_CYAN = "\x1b[36m"

_OUTPUT_LOCK = threading.Lock()


def _enable_windows_vt_mode(stream: TextIO) -> bool:
    """Attempt to enable ANSI escape processing on Windows consoles safely."""
    if os.name != "nt":
        return False
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle_id = -12 if stream is sys.stderr else -11
        handle = kernel32.GetStdHandle(handle_id)
        if handle in (0, -1):
            return False
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        enable_vt = 0x0004
        if mode.value & enable_vt:
            return True
        return bool(kernel32.SetConsoleMode(handle, mode.value | enable_vt))
    except Exception:
        return False


def supports_color(stream: TextIO | None = None) -> bool:
    """Determine whether subtle ANSI colors should be emitted to `stream`."""
    target = sys.stdout if stream is None else stream

    if os.environ.get("NO_COLOR", "") != "":
        return False

    term = (os.environ.get("TERM") or "").strip().lower()
    if term == "dumb":
        return False

    if os.environ.get("CLICOLOR", "") == "0":
        return False

    force = os.environ.get("FORCE_COLOR", "").strip()
    clicolor_force = os.environ.get("CLICOLOR_FORCE", "").strip()
    if (force and force != "0") or (clicolor_force and clicolor_force != "0"):
        return True

    isatty = getattr(target, "isatty", None)
    if not callable(isatty) or not isatty():
        return False

    if os.name == "nt":
        if (
            os.environ.get("WT_SESSION")
            or os.environ.get("TERM_PROGRAM")
            or os.environ.get("ANSICON")
            or os.environ.get("ConEmuANSI") == "ON"
        ):
            return True
        return _enable_windows_vt_mode(target)

    return True


def terminal_width(default: int = 80) -> int:
    """Return current terminal column width with a safe minimum."""
    try:
        cols = shutil.get_terminal_size((default, 24)).columns
        return max(32, cols)
    except Exception:
        return default


def format_bytes(size_bytes: int) -> str:
    """Format byte count concisely for terminal output."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{round(size_bytes / 1024)} KB"
    return f"{size_bytes / (1024 * 1024):.1f} MB"


class TerminalStyle:
    """Subtle, color-fallback-safe text styling for CLI streams."""

    def __init__(self, stream: TextIO | None = None, *, force_color: bool | None = None) -> None:
        self.stream = sys.stdout if stream is None else stream
        self.enabled = supports_color(self.stream) if force_color is None else force_color

    def _wrap(self, code: str, text: str) -> str:
        if not self.enabled or not text:
            return text
        return f"{code}{text}{_RESET}"

    def bold(self, text: str) -> str:
        return self._wrap(_BOLD, text)

    def dim(self, text: str) -> str:
        return self._wrap(_DIM, text)

    def red(self, text: str) -> str:
        return self._wrap(_RED, text)

    def green(self, text: str) -> str:
        return self._wrap(_GREEN, text)

    def yellow(self, text: str) -> str:
        return self._wrap(_YELLOW, text)

    def cyan(self, text: str) -> str:
        return self._wrap(_CYAN, text)

    def tone(self, name: str, text: str) -> str:
        """Apply a style by name ("bold", "dim", "green", ...); unknown names leave text plain."""
        if name == "bold":
            return self.bold(text)
        if name == "dim":
            return self.dim(text)
        if name == "green":
            return self.green(text)
        if name == "cyan":
            return self.cyan(text)
        if name == "yellow":
            return self.yellow(text)
        if name == "red":
            return self.red(text)
        return text


def emit_lines(lines: list[str], *, stream: TextIO | None = None) -> None:
    """Print lines atomically under a lock so concurrent callbacks stay readable."""
    target = sys.stdout if stream is None else stream
    payload = "\n".join(lines)
    with _OUTPUT_LOCK:
        print(payload, file=target, flush=True)


def format_kv_line(
    label: str,
    value: str,
    *,
    style: TerminalStyle,
    label_width: int = 9,
    value_tone: str = "",
    width: int | None = None,
) -> list[str]:
    """Format a key-value pair neatly, stacking when terminal width is very narrow."""
    cols = terminal_width() if width is None else width
    rendered_val = style.tone(value_tone, value) if value_tone else value
    if cols < 50 or (cols < 64 and len(value) + label_width + 4 > cols):
        return [
            f"  {style.dim(label + ':')}",
            f"    {rendered_val}",
        ]
    padded = label.ljust(label_width)
    return [f"  {style.dim(padded)}  {rendered_val}"]


def print_status(
    kind: str,
    message: str,
    *,
    hint: str | None = None,
    stream: TextIO | None = None,
) -> None:
    """Print a concise git/uv-style status message with an optional actionable hint."""
    target = (sys.stderr if kind in ("error", "warn") else sys.stdout) if stream is None else stream
    style = TerminalStyle(target)
    if kind == "ok":
        prefix = style.green("ok:")
    elif kind == "warn":
        prefix = style.yellow("warn:")
    elif kind == "error":
        prefix = style.red("error:")
    else:
        prefix = style.dim("info:")

    lines = [f"{prefix} {message}"]
    if hint:
        lines.append(f"{style.dim('hint:')} {hint}")
    emit_lines(lines, stream=target)


def print_error(
    message: str,
    *,
    hint: str | None = None,
    stream: TextIO | None = None,
) -> None:
    """Print an actionable error message cleanly to stderr."""
    print_status("error", message, hint=hint, stream=sys.stderr if stream is None else stream)


def print_unexpected_error(
    exc: BaseException,
    *,
    verbose: bool = False,
    stream: TextIO | None = None,
) -> None:
    """Print a clean error summary, reserving full tracebacks for --verbose."""
    target = sys.stderr if stream is None else stream
    if verbose:
        print_status("error", f"{type(exc).__name__}: {exc}", stream=target)
        with _OUTPUT_LOCK:
            traceback.print_exc(file=target)
    else:
        detail = str(exc).strip() or type(exc).__name__
        print_status(
            "error",
            detail,
            hint="run again with --verbose for diagnostic details",
            stream=target,
        )
