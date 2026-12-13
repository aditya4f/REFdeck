"""Cross-platform clipboard integration without mandatory external dependencies."""

from __future__ import annotations

from dataclasses import dataclass
import os

# Termux:API dispatches through the Android app and often needs >1.5 s on a cold
# start; a short timeout produced spurious "timed out" clipboard failures.
TERMUX_CLIPBOARD_TIMEOUT_SECONDS = 5.0
import platform
import shutil
import subprocess


@dataclass(frozen=True)
class ClipboardResult:
    """Result of attempting to copy text into the system clipboard."""

    success: bool
    backend: str | None = None
    error: str | None = None


def _run_clipboard_command(
    cmd: list[str],
    backend: str,
    text: str,
    timeout_seconds: float = 1.5,
    *,
    input_bytes: bytes | None = None,
) -> ClipboardResult:
    """Run a clipboard CLI helper safely with timeout and detached output pipes."""
    try:
        if input_bytes is not None:
            proc = subprocess.run(
                cmd,
                input=input_bytes,
                timeout=timeout_seconds,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                check=False,
            )
            err_raw = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
        else:
            proc = subprocess.run(
                cmd,
                input=text,
                text=True,
                timeout=timeout_seconds,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                check=False,
            )
            err_raw = (proc.stderr or "").strip()
    except subprocess.TimeoutExpired:
        return ClipboardResult(success=False, backend=backend, error="timed out")
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return ClipboardResult(success=False, backend=backend, error=str(exc))

    if proc.returncode != 0:
        err_msg = err_raw or f"exit code {proc.returncode}"
        return ClipboardResult(success=False, backend=backend, error=err_msg)

    return ClipboardResult(success=True, backend=backend)


def detect_clipboard_backend() -> tuple[str | None, str]:
    """Detect available system clipboard backend without writing to the clipboard."""
    termux_cmd = shutil.which("termux-clipboard-set")
    if termux_cmd:
        return ("termux-clipboard-set", termux_cmd)

    system = platform.system()
    if system == "Darwin":
        pbcopy_cmd = shutil.which("pbcopy")
        return ("pbcopy", pbcopy_cmd) if pbcopy_cmd else (None, "pbcopy not found on PATH")

    if system == "Windows":
        clip_cmd = shutil.which("clip")
        if clip_cmd:
            return ("clip", clip_cmd)
        ps_cmd = shutil.which("pwsh") or shutil.which("powershell")
        return ("powershell", ps_cmd) if ps_cmd else (None, "neither clip nor PowerShell found")

    if os.environ.get("WAYLAND_DISPLAY"):
        wl_copy = shutil.which("wl-copy")
        if wl_copy:
            return ("wl-copy", wl_copy)
    if os.environ.get("DISPLAY"):
        xclip = shutil.which("xclip")
        if xclip:
            return ("xclip", xclip)
        xsel = shutil.which("xsel")
        if xsel:
            return ("xsel", xsel)

    if os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"):
        return (None, "install wl-copy, xclip, or xsel for desktop clipboard support")
    return (None, "no display server or termux-clipboard-set detected")


def copy_text(text: str) -> ClipboardResult:
    """Copy text to the platform clipboard if an available backend succeeds.

    Never raises exceptions; clipboard failures must not break uploads.
    """
    if not text:
        return ClipboardResult(success=False, error="Nothing to copy.")

    # Prefer Termux clipboard integration whenever termux-clipboard-set is available.
    termux_cmd = shutil.which("termux-clipboard-set")
    if termux_cmd:
        return _run_clipboard_command(
            [termux_cmd],
            "termux-clipboard-set",
            text,
            timeout_seconds=TERMUX_CLIPBOARD_TIMEOUT_SECONDS,
        )

    system = platform.system()

    if system == "Darwin":
        pbcopy_cmd = shutil.which("pbcopy")
        if pbcopy_cmd:
            return _run_clipboard_command([pbcopy_cmd], "pbcopy", text)
        return ClipboardResult(success=False, error="pbcopy unavailable.")

    if system == "Windows":
        clip_cmd = shutil.which("clip")
        if clip_cmd:
            utf16_payload = b"\xff\xfe" + text.encode("utf-16-le")
            res = _run_clipboard_command(
                [clip_cmd], "clip", text, input_bytes=utf16_payload
            )
            if res.success:
                return res
        ps_cmd = shutil.which("pwsh") or shutil.which("powershell")
        if ps_cmd:
            return _run_clipboard_command(
                [
                    ps_cmd,
                    "-NoProfile",
                    "-Command",
                    "$v = [Console]::In.ReadToEnd(); Set-Clipboard -Value $v",
                ],
                "powershell",
                text,
            )
        return ClipboardResult(success=False, error="No Windows clipboard utility available.")

    # Linux / BSD desktop environments (Wayland or X11).
    if os.environ.get("WAYLAND_DISPLAY"):
        wl_copy = shutil.which("wl-copy")
        if wl_copy:
            res = _run_clipboard_command([wl_copy], "wl-copy", text)
            if res.success:
                return res

    if os.environ.get("DISPLAY"):
        xclip = shutil.which("xclip")
        if xclip:
            res = _run_clipboard_command(
                [xclip, "-selection", "clipboard"], "xclip", text
            )
            if res.success:
                return res

        xsel = shutil.which("xsel")
        if xsel:
            res = _run_clipboard_command(
                [xsel, "--clipboard", "--input"], "xsel", text
            )
            if res.success:
                return res

    return ClipboardResult(success=False, error="No clipboard utility available.")
