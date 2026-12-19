"""CLI entry point, subcommands, server lifecycle, and structured terminal UI."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import errno
import json
import os
from pathlib import Path
import platform
import shutil
import signal
import socket
import subprocess
import sys
import threading
import webbrowser

from refdeck import __version__
from refdeck.clipboard import copy_text
from refdeck.commands_config import CommandConfigError, load_commands_config
from refdeck.config import (
    DEFAULT_HOST,
    RefdeckConfig,
    load_user_settings,
    validate_storage_dir_name,
)
from refdeck.doctor import run_doctor
from refdeck.extra_cli import resolve_storage_name, run_rdclean, run_rdclip, run_rdconfig, run_rdlist
from refdeck.rename_cli import run_rdrename
from refdeck.security import generate_session_token
from refdeck.server import RefdeckHTTPServer, create_server
from refdeck.session import (
    SessionRecord,
    build_session_record,
    get_active_session,
    is_port_reachable,
    is_process_alive,
    remove_session_record,
    write_session_record,
)
from refdeck.storage import (
    ReferenceFile,
    StorageError,
    StorageManager,
    StorageUnavailableError,
    ensure_agent_ignore,
    ensure_gitignore,
)
from refdeck.term import (
    TerminalStyle,
    emit_lines,
    format_bytes,
    format_kv_line,
    print_error,
    print_status,
    print_unexpected_error,
    terminal_width,
)
from refdeck.uploader import UploadItemError

_SUBCOMMANDS = frozenset(
    {
        "serve",
        "list",
        "status",
        "open",
        "clean",
        "doctor",
        "config",
        "version",
        "rename",
        "clip",
    }
)


def _valid_port(value: str) -> int:
    """Parse and validate a TCP port in the range 1..65535."""
    try:
        port = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid port value: {value!r}") from exc
    if not (1 <= port <= 65535):
        raise argparse.ArgumentTypeError("port must be between 1 and 65535")
    return port


def _configured_prog(action: str, fallback: str) -> str:
    """Return configured command name for parser help text."""
    try:
        return load_commands_config().get_command(action)
    except CommandConfigError:
        return fallback


def build_parser(prog: str | None = None) -> argparse.ArgumentParser:
    """Create the argument parser for `refdeck` server mode and subcommands."""
    cmd = prog or _configured_prog("serve", "refdeck")
    parser = argparse.ArgumentParser(
        prog=cmd,
        description="Start a local upload server saving reference files into refds/.",
        epilog=(
            "subcommands:\n"
            f"  {cmd} list      list stored references\n"
            f"  {cmd} status    show project and active server status\n"
            f"  {cmd} open      open active upload page in browser\n"
            f"  {cmd} clean     safely remove selected, old, or temporary files\n"
            f"  {cmd} doctor    diagnose Termux, storage, clipboard, and server setup\n"
            f"  {cmd} config    view and update persistent configuration\n"
            f"  {cmd} version   show version information\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "-p",
        "--port",
        type=_valid_port,
        default=None,
        help="Local port on 127.0.0.1 (default: automatic).",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not open the upload URL in a browser automatically.",
    )
    parser.add_argument(
        "-d",
        "--directory",
        type=Path,
        default=None,
        help="Target project directory (default: current working directory).",
    )
    parser.add_argument(
        "-s",
        "--storage",
        default=None,
        help="Storage directory name inside project (default: refds or configured storage_dir).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Allow starting another REFdeck instance even if one is already running here.",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Show detailed runtime limits and diagnostics on errors.",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"REFdeck v{__version__}",
    )
    return parser


def bind_local_socket(port: int | None = None, host: str = DEFAULT_HOST) -> socket.socket:
    """Bind a TCP socket exclusively to localhost (`127.0.0.1`)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "posix":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        elif hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind((host, port or 0))
        return sock
    except OSError:
        sock.close()
        raise


_TERMUX_BROWSER_TIMEOUT_SECONDS = 10.0
_TERMUX_FAILURE_PREFIXES = ("error:",)
_TERMUX_FAILURE_MARKERS = (
    "activitynotfoundexception",
    "unable to resolve intent",
    "permission denied",
    "no such file or directory",
    "command not found",
    ": not found",
    "usage: termux-open-url",
    "usage: termux-open",
    "writable dex file",
    "securityexception",
    "not allowed to start",
)
_TERMUX_WARNING_MARKERS = (
    "warning: activity not started",
    "brought to the front",
    "delivered to currently running top-most instance",
)


@dataclass(frozen=True)
class BrowserLaunchResult:
    """Outcome of attempting to open a URL in the user's browser."""

    status: str  # "opened", "unverified", "failed"
    detail: str | None = None

    @property
    def ok(self) -> bool:
        return self.status != "failed"


def _first_nonempty_line(text: str, *, max_len: int = 120) -> str | None:
    for raw in text.splitlines():
        line = raw.strip()
        if line:
            return line if len(line) <= max_len else line[: max_len - 3] + "..."
    return None


def _is_termux_or_android_env(
    termux_open_url: str | None,
    termux_open: str | None,
) -> bool:
    return bool(
        termux_open_url
        or termux_open
        or sys.platform == "android"
        or platform.system() == "Android"
        or os.environ.get("TERMUX_VERSION")
        or os.environ.get("PREFIX", "").startswith("/data/data/com.termux")
        or os.environ.get("ANDROID_ROOT")
    )


def _run_termux_browser_cmd(
    cmd_path: str,
    url: str,
    *,
    unverified_on_zero: bool = False,
) -> tuple[BrowserLaunchResult | None, bool]:
    """Run a Termux/Android browser opener and classify its result.

    Returns `(result, can_fallback)` where `can_fallback` is True only if the
    command could not be executed at all (e.g. missing binary or permissions).
    """
    try:
        proc = subprocess.run(
            [cmd_path, url],
            timeout=_TERMUX_BROWSER_TIMEOUT_SECONDS,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )
    except subprocess.TimeoutExpired:
        # `am` launches via app_process/Binder and can dispatch the Intent even
        # before the wrapper returns. Treat timeouts as unverified, not failed.
        return (
            BrowserLaunchResult("unverified", "launcher timed out awaiting confirmation"),
            False,
        )
    except OSError as exc:
        return (BrowserLaunchResult("failed", str(exc)), True)
    except subprocess.SubprocessError as exc:
        return (BrowserLaunchResult("failed", str(exc)), False)

    combined = "\n".join(part for part in (proc.stdout, proc.stderr) if part).strip()
    lower = combined.lower()
    lines_lower = [line.strip().lower() for line in combined.splitlines() if line.strip()]
    has_explicit_failure = (
        any(line.startswith(_TERMUX_FAILURE_PREFIXES) for line in lines_lower)
        or any(marker in lower for marker in _TERMUX_FAILURE_MARKERS)
    )

    if proc.returncode in (126, 127):
        return (
            BrowserLaunchResult(
                "failed",
                _first_nonempty_line(combined) or f"exit code {proc.returncode}",
            ),
            True,
        )

    if has_explicit_failure or proc.returncode < 0 or proc.returncode > 128:
        return (
            BrowserLaunchResult(
                "failed",
                _first_nonempty_line(combined) or f"exit code {proc.returncode}",
            ),
            False,
        )

    if proc.returncode == 0:
        if unverified_on_zero:
            return (
                BrowserLaunchResult("unverified", f"{Path(cmd_path).name} dispatched"),
                False,
            )
        return (BrowserLaunchResult("opened", Path(cmd_path).name), False)

    if any(marker in lower for marker in _TERMUX_WARNING_MARKERS):
        return (BrowserLaunchResult("opened", _first_nonempty_line(combined)), False)

    # Android/Termux tools (e.g., `am start` hitting post-dispatch AppOps
    # SyncNotedAppOp NullPointerException on Android 14+) can exit non-zero even
    # when the browser already opened. Avoid false failure warnings.
    return (
        BrowserLaunchResult(
            "unverified",
            f"{Path(cmd_path).name} exited with code {proc.returncode}",
        ),
        False,
    )


def _try_webbrowser_open(url: str) -> BrowserLaunchResult:
    try:
        if webbrowser.open(url, new=2):
            return BrowserLaunchResult("opened", "webbrowser")
        return BrowserLaunchResult("failed", "no browser launcher available")
    except Exception as exc:
        return BrowserLaunchResult("failed", str(exc))


def launch_browser(url: str) -> BrowserLaunchResult:
    """Attempt to open `url` in the user's browser with platform-aware verification."""
    if (
        os.environ.get("SSH_CONNECTION")
        or os.environ.get("SSH_CLIENT")
        or os.environ.get("SSH_TTY")
    ):
        return BrowserLaunchResult("failed", "SSH session detected")

    termux_open_url = shutil.which("termux-open-url")
    termux_open = shutil.which("termux-open")
    is_termux = _is_termux_or_android_env(termux_open_url, termux_open)

    last_failure: BrowserLaunchResult | None = None

    if termux_open_url:
        res, can_fallback = _run_termux_browser_cmd(termux_open_url, url)
        assert res is not None
        if not can_fallback:
            if res.status == "failed" and (
                os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
            ):
                wb_res = _try_webbrowser_open(url)
                if wb_res.status != "failed":
                    return wb_res
            return res
        last_failure = res

    if is_termux and termux_open:
        res, can_fallback = _run_termux_browser_cmd(
            termux_open,
            url,
            unverified_on_zero=True,
        )
        assert res is not None
        if not can_fallback:
            return res
        last_failure = res

    wb_res = _try_webbrowser_open(url)
    if wb_res.status != "failed":
        return wb_res
    return last_failure or wb_res


def open_browser_url(url: str) -> bool:
    """Attempt to open the upload URL in the user's browser safely."""
    return launch_browser(url).ok


_DEFAULT_OPEN_BROWSER_URL = open_browser_url


def _resolve_browser_launch(url: str) -> BrowserLaunchResult:
    if open_browser_url is not _DEFAULT_OPEN_BROWSER_URL:
        return BrowserLaunchResult("opened" if open_browser_url(url) else "failed")
    return launch_browser(url)


def format_upload_notification(
    refs: list[ReferenceFile],
    *,
    style: TerminalStyle | None = None,
) -> str:
    """Format uploaded filenames and absolute paths concisely for the terminal."""
    st = style or TerminalStyle(sys.stdout)
    cols = terminal_width()
    count = len(refs)
    heading = st.green(f"Uploaded {count} reference{'s' if count != 1 else ''}:")
    lines = ["", heading]
    for ref in refs:
        size_label = format_bytes(ref.size_bytes)
        fmt_tag = ref.fmt or ""
        path_str = str(ref.path)
        meta = f"{ref.ref_key} ({fmt_tag}, {size_label})" if fmt_tag else f"{ref.ref_key} ({size_label})"
        if len(meta) + len(path_str) + 6 <= cols:
            lines.append(f"  {st.bold(ref.ref_key)} {st.dim(f'({size_label})')}  {path_str}")
        else:
            lines.append(f"  {st.bold(ref.ref_key)} {st.dim(f'({size_label})')}")
            lines.append(f"    {path_str}")
    return "\n".join(lines)


def _copy_paths_in_background(payload: str) -> None:
    """Copy uploaded paths to clipboard asynchronously and report outcome concisely."""

    def _worker() -> None:
        res = copy_text(payload)
        st = TerminalStyle(sys.stdout)
        if res.success:
            emit_lines([f"  {st.dim('Clipboard')}   {st.green('copied')} {st.dim(f'({res.backend})')}"])
        else:
            reason = (res.error or "unavailable").strip()
            emit_lines([f"  {st.dim('Clipboard')}   {st.dim(f'skipped ({reason})')}"])

    thread = threading.Thread(
        target=_worker,
        daemon=True,
        name="refdeck-clipboard",
    )
    thread.start()


def _handle_uploaded_files(refs: list[ReferenceFile]) -> None:
    """Print saved filenames/paths and copy them to clipboard when enabled."""
    style = TerminalStyle(sys.stdout)
    emit_lines([format_upload_notification(refs, style=style)])
    if bool(load_user_settings().get("auto_clipboard", True)):
        clipboard_payload = "\n".join(str(ref.path) for ref in refs)
        _copy_paths_in_background(clipboard_payload)


def _handle_upload_errors(errors: list[UploadItemError]) -> None:
    """Report failed or rejected uploads concisely to stderr without stack traces."""
    style = TerminalStyle(sys.stderr)
    count = len(errors)
    lines = ["", style.red(f"Upload failed ({count} item{'s' if count != 1 else ''}):")]
    for err in errors:
        lines.append(f"  {style.bold(err.original_name)}  {err.error}")
    emit_lines(lines, stream=sys.stderr)


def _handle_renamed_file(old_name: str, ref: ReferenceFile) -> None:
    """Print the new filename/path after a rename/move and sync clipboard when enabled."""
    style = TerminalStyle(sys.stdout)
    size_label = format_bytes(ref.size_bytes)
    lines = [
        "",
        style.green("Updated reference:"),
        f"  {style.dim(old_name)} -> {style.bold(ref.ref_key)} {style.dim(f'({size_label})')}",
        f"  {ref.path}",
    ]
    emit_lines(lines)
    if bool(load_user_settings().get("auto_clipboard", True)):
        _copy_paths_in_background(str(ref.path))


def _handle_deleted_files(refs: list[ReferenceFile]) -> None:
    """Print concise terminal feedback when references are deleted via web UI."""
    style = TerminalStyle(sys.stdout)
    count = len(refs)
    lines = ["", style.yellow(f"Deleted {count} reference{'s' if count != 1 else ''}:")]
    for ref in refs:
        lines.append(f"  {style.bold(ref.ref_key)}  {style.dim(str(ref.path))}")
    emit_lines(lines)


def serve_until_interrupted(server: RefdeckHTTPServer) -> None:
    """Run RefdeckHTTPServer and shut down cleanly on SIGINT, SIGTERM, SIGBREAK, or KeyboardInterrupt."""
    stop_event = threading.Event()
    server_thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.2},
        daemon=True,
        name="refdeck-http",
    )

    prev_sigint = None
    prev_sigterm = None
    prev_sigbreak = None
    is_main = threading.current_thread() is threading.main_thread()

    if is_main:
        def _handle_signal(_signum: int, _frame: object) -> None:
            stop_event.set()

        prev_sigint = signal.getsignal(signal.SIGINT)
        signal.signal(signal.SIGINT, _handle_signal)
        if hasattr(signal, "SIGTERM"):
            prev_sigterm = signal.getsignal(signal.SIGTERM)
            signal.signal(signal.SIGTERM, _handle_signal)
        if hasattr(signal, "SIGBREAK"):
            prev_sigbreak = signal.getsignal(signal.SIGBREAK)
            signal.signal(signal.SIGBREAK, _handle_signal)

    server_thread.start()
    try:
        while not stop_event.is_set() and server_thread.is_alive():
            stop_event.wait(0.25)
    except KeyboardInterrupt:
        stop_event.set()
    finally:
        if is_main:
            if prev_sigint is not None:
                signal.signal(signal.SIGINT, prev_sigint)
            if prev_sigterm is not None and hasattr(signal, "SIGTERM"):
                signal.signal(signal.SIGTERM, prev_sigterm)
            if prev_sigbreak is not None and hasattr(signal, "SIGBREAK"):
                signal.signal(signal.SIGBREAK, prev_sigbreak)
        server.shutdown()
        server_thread.join(timeout=5.0)
        server.server_close()


def run_status(argv: list[str] | None = None) -> int:
    """Show current project, storage, and active REFdeck server status."""
    parser = argparse.ArgumentParser(
        prog="refdeck status",
        description="Show current project, storage summary, and server session status.",
    )
    parser.add_argument("-d", "--directory", type=Path, default=None, help="Project directory.")
    parser.add_argument("-s", "--storage", default=None, help="Storage directory name override.")
    parser.add_argument("--json", action="store_true", help="Output status as JSON.")
    parser.add_argument("-v", "--verbose", action="store_true", help="Show extra details.")
    args = parser.parse_args(argv)

    target_dir = args.directory if args.directory is not None else Path.cwd()
    try:
        resolved_proj = target_dir.resolve(strict=True)
    except OSError:
        print_error(f"project directory does not exist: {target_dir}")
        return 1

    try:
        storage_name = resolve_storage_name(args.storage)
    except ValueError as exc:
        print_error(str(exc))
        return 1

    storage_path = resolved_proj / storage_name
    ref_count = 0
    groups: list[str] = []
    storage_state = "not initialized"
    if storage_path.is_dir() and not storage_path.is_symlink():
        try:
            # Inspection only: never create, probe-write, or sweep temp files.
            mgr = StorageManager(resolved_proj, storage_dir_name=storage_name, read_only=True)
            refs = mgr.list_references()
            groups = mgr.list_groups()
            ref_count = len(refs)
            storage_state = "ready" if os.access(storage_path, os.W_OK) else "ready, read-only"
        except StorageError as exc:
            storage_state = f"unavailable ({exc})"
    elif storage_path.is_symlink():
        storage_state = "unsafe symlink"

    active = get_active_session(resolved_proj, cleanup_stale=True)

    if args.json:
        payload = {
            "version": __version__,
            "project_dir": str(resolved_proj),
            "storage_dir": f"{storage_path}/",
            "storage_state": storage_state,
            "references_count": ref_count,
            "groups": groups,
            "server_running": active is not None,
            "server": (
                {
                    "pid": active.pid,
                    "host": active.host,
                    "port": active.port,
                    "address": f"http://{active.host}:{active.port}",
                    "started_at": active.started_at,
                }
                if active is not None
                else None
            ),
        }
        print(json.dumps(payload, indent=2))
        return 0

    style = TerminalStyle(sys.stdout)
    lines = [style.bold(f"REFdeck status (v{__version__})"), ""]
    lines.extend(format_kv_line("Project", str(resolved_proj), style=style, label_width=10))
    lines.extend(
        format_kv_line(
            "Storage",
            f"{storage_path}/ ({storage_state}, {ref_count} reference{'s' if ref_count != 1 else ''})",
            style=style,
            label_width=10,
        )
    )
    if groups:
        lines.extend(format_kv_line("Groups", ", ".join(groups), style=style, label_width=10, value_tone="dim"))
    if active is not None:
        lines.extend(
            format_kv_line(
                "Server",
                f"running at http://{active.host}:{active.port} (PID {active.pid})",
                style=style,
                label_width=10,
                value_tone="green",
            )
        )
    else:
        lines.extend(format_kv_line("Server", "stopped", style=style, label_width=10, value_tone="dim"))
    emit_lines(lines)
    return 0


def run_open(argv: list[str] | None = None) -> int:
    """Open the upload URL of an active REFdeck server session for this project."""
    parser = argparse.ArgumentParser(
        prog="refdeck open",
        description="Open the active REFdeck upload URL in your browser.",
    )
    parser.add_argument("-d", "--directory", type=Path, default=None, help="Project directory.")
    parser.add_argument("-v", "--verbose", action="store_true", help="Show extra details.")
    args = parser.parse_args(argv)

    target_dir = args.directory if args.directory is not None else Path.cwd()
    try:
        resolved_proj = target_dir.resolve(strict=True)
    except OSError:
        print_error(f"project directory does not exist: {target_dir}")
        return 1

    active = get_active_session(resolved_proj, cleanup_stale=True)
    if active is None:
        print_error(
            "no active REFdeck server found for this project",
            hint=f"run '{_configured_prog('serve', 'refdeck')}' in this directory to start a server",
        )
        return 1

    launch_res = _resolve_browser_launch(active.url)
    if launch_res.status == "opened":
        print_status("ok", f"opened browser for http://{active.host}:{active.port}")
        return 0
    if launch_res.status == "unverified":
        print_status(
            "info",
            f"browser launch requested for http://{active.host}:{active.port} (could not verify automatically)",
            hint="if the browser did not open, open the active upload URL printed in the server terminal",
            stream=sys.stdout,
        )
        return 0

    fail_msg = f"could not open browser automatically for http://{active.host}:{active.port}"
    if launch_res.detail:
        fail_msg = f"{fail_msg} ({launch_res.detail})"
    print_status(
        "warn",
        fail_msg,
        hint="open the active upload URL printed in the server terminal",
        stream=sys.stdout,
    )
    return 0


def run_version(argv: list[str] | None = None) -> int:
    """Print REFdeck version information cleanly."""
    parser = argparse.ArgumentParser(prog="refdeck version", description="Show REFdeck version.")
    parser.add_argument("-v", "--verbose", action="store_true", help="Show runtime environment info.")
    args = parser.parse_args(argv)

    emit_lines([f"REFdeck v{__version__}"])
    if args.verbose:
        py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
        emit_lines([f"  Python    {py_ver}", f"  Platform  {platform.system()} ({platform.machine()})"])
    return 0


def _render_startup_summary(
    *,
    storage: StorageManager,
    base_url: str,
    upload_url: str,
    browser_note: str,
    verbose: bool,
    settings: dict[str, object],
) -> list[str]:
    """Build clean, width-aware startup lines following git/uv visual hierarchy."""
    style = TerminalStyle(sys.stdout)
    lines = [style.bold(f"REFdeck v{__version__}"), ""]
    lines.extend(format_kv_line("Project", str(storage.project_dir), style=style, label_width=10))
    lines.extend(format_kv_line("Storage", f"{storage.storage_dir}/", style=style, label_width=10))
    lines.extend(format_kv_line("Server", base_url, style=style, label_width=10))
    lines.extend(format_kv_line("Status", "running", style=style, label_width=10, value_tone="green"))
    lines.append("")
    lines.append(f"  {style.bold('Upload URL:')}")
    lines.append(f"    {style.cyan(upload_url)}")
    lines.append("")
    lines.extend(format_kv_line("Browser", browser_note, style=style, label_width=10, value_tone="dim"))
    if verbose:
        max_mb = settings.get("max_file_size_mb", 15)
        max_files = settings.get("max_files_per_request", 20)
        rename_mode = "ON" if settings.get("rename_enabled", True) else "OFF"
        dup_mode = "ON" if settings.get("detect_duplicates", False) else "OFF"
        lines.extend(
            format_kv_line(
                "Limits",
                f"{max_mb} MB max, {max_files} files/batch, rename {rename_mode}, dup-check {dup_mode}",
                style=style,
                label_width=10,
                value_tone="dim",
            )
        )
    lines.append("")
    lines.append(style.dim("Press Ctrl+C to stop."))
    return lines


def _restore_previous_session(previous: SessionRecord | None) -> None:
    """After a `--force` instance exits, re-register the original server if it still runs.

    The forced instance overwrites the per-project session record; without this the
    original server would become invisible to `status`/`open` once we stop.
    """
    if previous is None or previous.pid == os.getpid():
        return
    if not (is_process_alive(previous.pid) and is_port_reachable(previous.host, previous.port)):
        return
    if get_active_session(Path(previous.project_dir), cleanup_stale=False) is not None:
        return
    try:
        write_session_record(previous)
    except OSError:
        pass


def _run_serve_impl(args: argparse.Namespace) -> int:
    target_dir = args.directory if args.directory is not None else Path.cwd()

    try:
        load_commands_config()
    except CommandConfigError as exc:
        print_error(
            str(exc),
            hint="fix commands.toml or run 'rdconfig commands' to inspect command configuration",
        )
        return 1

    try:
        storage_dir_name = (
            validate_storage_dir_name(args.storage)
            if args.storage is not None
            else str(load_user_settings().get("storage_dir", "refds"))
        )
    except ValueError as exc:
        print_error(str(exc), hint="choose a simple folder name such as 'refds'")
        return 1

    try:
        storage = StorageManager(project_dir=target_dir, storage_dir_name=storage_dir_name)
    except StorageUnavailableError as exc:
        print_error(
            str(exc),
            hint="verify folder exists and is writable, or choose another path with --directory",
        )
        return 1
    except StorageError as exc:
        print_error(str(exc), hint="check project directory state and permissions")
        return 1

    existing = get_active_session(storage.project_dir, cleanup_stale=True)
    if existing is not None and not args.force:
        print_error(
            f"REFdeck server already running for this project on http://{existing.host}:{existing.port} (PID {existing.pid})",
            hint="run 'refdeck open' to open it, 'refdeck status' to inspect, or pass --force",
        )
        return 1

    settings = load_user_settings()
    gi_result = None
    agent_ignore_result = None
    if settings.get("auto_gitignore", True):
        gi_result = ensure_gitignore(storage.project_dir, entry=f"{storage.storage_dir_name}/")
        # .gitignore also hides refds/ from coding-agent "@" file search; .ignore
        # (never read by Git) re-includes it for those tools.
        agent_ignore_result = ensure_agent_ignore(storage.project_dir, storage.storage_dir_name)

    try:
        sock = bind_local_socket(port=args.port, host=DEFAULT_HOST)
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE and args.port is not None:
            print_error(
                f"port {args.port} is already in use on {DEFAULT_HOST}",
                hint="pick another port with --port <PORT> or omit --port for automatic selection",
            )
        elif exc.errno == errno.EACCES and args.port is not None:
            print_error(
                f"permission denied binding port {args.port} on {DEFAULT_HOST}",
                hint="choose an unprivileged port >= 1024 with --port <PORT>",
            )
        else:
            print_error(
                f"unable to bind local server on {DEFAULT_HOST}: {exc}",
                hint="check local loopback networking or specify a different --port",
            )
        return 1

    server: RefdeckHTTPServer | None = None
    session_written = False
    try:
        actual_port = int(sock.getsockname()[1])
        token = generate_session_token()
        config = RefdeckConfig(
            project_dir=storage.project_dir,
            port=actual_port,
            token=token,
            host=DEFAULT_HOST,
            storage_dir_name=storage.storage_dir_name,
        )
        server = create_server(
            config=config,
            storage=storage,
            on_upload=_handle_uploaded_files,
            on_upload_error=_handle_upload_errors,
            on_rename=_handle_renamed_file,
            on_delete=_handle_deleted_files,
            prebound_socket=sock,
        )

        base_url = f"http://{DEFAULT_HOST}:{actual_port}"
        upload_url = f"{base_url}/?token={token}"

        try:
            write_session_record(
                build_session_record(
                    project_dir=storage.project_dir,
                    storage_dir=storage.storage_dir,
                    host=DEFAULT_HOST,
                    port=actual_port,
                    url=upload_url,
                    version=__version__,
                )
            )
            session_written = True
        except OSError:
            pass

        should_open_browser = (not args.no_browser) and bool(
            settings.get("open_browser_default", True)
        )
        browser_note = "disabled (--no-browser)" if args.no_browser else "disabled (config OFF)"
        browser_launch: BrowserLaunchResult | None = None
        if should_open_browser:
            browser_launch = _resolve_browser_launch(upload_url)
            if browser_launch.status == "opened":
                browser_note = "opened automatically"
            elif browser_launch.status == "unverified":
                browser_note = "launch requested (could not verify automatically)"
            else:
                browser_note = "manual launch needed"

        emit_lines(
            _render_startup_summary(
                storage=storage,
                base_url=base_url,
                upload_url=upload_url,
                browser_note=browser_note,
                verbose=bool(args.verbose),
                settings=settings,
            )
        )

        for ignore_result in (gi_result, agent_ignore_result):
            if ignore_result is not None and ignore_result.warning:
                print_status("warn", ignore_result.warning)
        if browser_launch is not None and browser_launch.status == "unverified":
            print_status(
                "info",
                "browser launch requested; open the Upload URL above if it did not open",
                stream=sys.stdout,
            )
        elif browser_launch is not None and browser_launch.status == "failed":
            fail_msg = "could not open browser automatically"
            if browser_launch.detail:
                fail_msg = f"{fail_msg} ({browser_launch.detail})"
            print_status(
                "warn",
                fail_msg,
                hint="open the Upload URL above in your browser",
                stream=sys.stdout,
            )

        serve_until_interrupted(server)
    finally:
        if session_written:
            remove_session_record(storage.project_dir, expected_pid=os.getpid())
            _restore_previous_session(existing)
        if server is None:
            try:
                sock.close()
            except OSError:
                pass
        storage.cleanup_temp_files()
        st = TerminalStyle(sys.stdout)
        emit_lines(["", st.dim("REFdeck stopped.")])
    return 0


def run_cli(argv: list[str] | None = None) -> int:
    """Execute REFdeck CLI subcommands or upload server safely."""
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if raw_args and raw_args[0] in _SUBCOMMANDS:
        subcmd, rest = raw_args[0], raw_args[1:]
        if subcmd == "list":
            return run_rdlist(rest)
        if subcmd == "status":
            return run_status(rest)
        if subcmd == "open":
            return run_open(rest)
        if subcmd == "clean":
            return run_rdclean(rest)
        if subcmd == "doctor":
            return run_doctor(rest)
        if subcmd == "config":
            return run_rdconfig(rest)
        if subcmd == "version":
            return run_version(rest)
        if subcmd == "rename":
            return run_rdrename(rest)
        if subcmd == "clip":
            return run_rdclip(rest)
        raw_args = rest

    parser = build_parser()
    args = parser.parse_args(raw_args)
    try:
        return _run_serve_impl(args)
    except Exception as exc:
        print_unexpected_error(exc, verbose=bool(getattr(args, "verbose", False)))
        return 1


def main(argv: list[str] | None = None) -> int:
    """Console script entry point for `refdeck`."""
    return run_cli(argv)


if __name__ == "__main__":
    raise SystemExit(main())
