"""CLI entry point, server binding, browser launch, and structured terminal UI."""

from __future__ import annotations

import argparse
import errno
import os
from pathlib import Path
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
from refdeck.config import DEFAULT_HOST, RefdeckConfig, load_user_settings
from refdeck.security import generate_session_token
from refdeck.server import RefdeckHTTPServer, create_server
from refdeck.storage import (
    ReferenceFile,
    StorageError,
    StorageManager,
    StorageUnavailableError,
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
    """Create the argument parser for `refdeck`."""
    parser = argparse.ArgumentParser(
        prog=prog or _configured_prog("serve", "refdeck"),
        description="Start a local upload server saving reference images into refds/.",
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


def open_browser_url(url: str) -> bool:
    """Attempt to open the upload URL in the user's browser safely."""
    if (
        os.environ.get("SSH_CONNECTION")
        or os.environ.get("SSH_CLIENT")
        or os.environ.get("SSH_TTY")
    ):
        return False

    termux_open = shutil.which("termux-open-url")
    if termux_open:
        try:
            proc = subprocess.run(
                [termux_open, url],
                timeout=3.0,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            if proc.returncode == 0:
                return True
        except (OSError, subprocess.SubprocessError):
            pass

    try:
        return bool(webbrowser.open(url, new=2))
    except Exception:
        return False


def format_upload_notification(
    refs: list[ReferenceFile],
    *,
    style: TerminalStyle | None = None,
) -> str:
    """Format uploaded filenames and absolute paths concisely for the terminal."""
    st = style or TerminalStyle(sys.stdout)
    cols = terminal_width()
    count = len(refs)
    heading = st.green(f"Uploaded {count} image{'s' if count != 1 else ''}:")
    lines = ["", heading]
    for ref in refs:
        size_label = format_bytes(ref.size_bytes)
        path_str = str(ref.path)
        meta = f"{ref.name} ({size_label})"
        if len(meta) + len(path_str) + 6 <= cols:
            lines.append(f"  {st.bold(ref.name)} {st.dim(f'({size_label})')}  {path_str}")
        else:
            lines.append(f"  {st.bold(ref.name)} {st.dim(f'({size_label})')}")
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
    """Print the new filename/path after a rename and sync clipboard when enabled."""
    style = TerminalStyle(sys.stdout)
    size_label = format_bytes(ref.size_bytes)
    lines = [
        "",
        style.green("Renamed reference:"),
        f"  {style.dim(old_name)} -> {style.bold(ref.name)} {style.dim(f'({size_label})')}",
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
        lines.append(f"  {style.bold(ref.name)}  {style.dim(str(ref.path))}")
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
        clip_mode = "ON" if settings.get("auto_clipboard", True) else "OFF"
        lines.extend(
            format_kv_line(
                "Limits",
                f"{max_mb} MB max, {max_files} files/batch, rename {rename_mode}, clipboard {clip_mode}",
                style=style,
                label_width=10,
                value_tone="dim",
            )
        )
    lines.append("")
    lines.append(style.dim("Press Ctrl+C to stop."))
    return lines


def _run_cli_impl(args: argparse.Namespace) -> int:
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
        storage = StorageManager(project_dir=target_dir)
    except StorageUnavailableError as exc:
        print_error(
            str(exc),
            hint="verify folder exists and is writable, or choose another path with --directory",
        )
        return 1
    except StorageError as exc:
        print_error(str(exc), hint="check project directory state and permissions")
        return 1

    settings = load_user_settings()
    gi_result = (
        ensure_gitignore(storage.project_dir)
        if settings.get("auto_gitignore", True)
        else None
    )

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
    try:
        actual_port = int(sock.getsockname()[1])
        token = generate_session_token()
        config = RefdeckConfig(
            project_dir=storage.project_dir,
            port=actual_port,
            token=token,
            host=DEFAULT_HOST,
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

        should_open_browser = (not args.no_browser) and bool(
            settings.get("open_browser_default", True)
        )
        browser_note = "disabled (--no-browser)" if args.no_browser else "disabled (config OFF)"
        browser_failed = False
        if should_open_browser:
            if open_browser_url(upload_url):
                browser_note = "opened automatically"
            else:
                browser_note = "manual launch needed"
                browser_failed = True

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

        if gi_result is not None and gi_result.warning:
            print_status("warn", gi_result.warning)
        if browser_failed:
            print_status(
                "warn",
                "could not open browser automatically",
                hint="open the Upload URL above in your browser",
                stream=sys.stdout,
            )

        serve_until_interrupted(server)
    finally:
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
    """Execute REFdeck CLI with safe top-level error reporting."""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return _run_cli_impl(args)
    except Exception as exc:
        print_unexpected_error(exc, verbose=bool(getattr(args, "verbose", False)))
        return 1


def main(argv: list[str] | None = None) -> int:
    """Console script entry point for `refdeck`."""
    return run_cli(argv)


if __name__ == "__main__":
    raise SystemExit(main())
