"""CLI entry point, server binding, browser launch, and terminal output."""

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
    ensure_gitignore,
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
    """Create the argument parser for `refdeck`."""
    parser = argparse.ArgumentParser(
        prog=prog or _configured_prog("serve", "refdeck"),
        description="Upload reference images locally into your project's refds/ directory.",
    )
    parser.add_argument(
        "-p",
        "--port",
        type=_valid_port,
        default=None,
        help="Local port on 127.0.0.1 (default: random available port).",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not attempt to open the browser automatically.",
    )
    parser.add_argument(
        "-d",
        "--directory",
        type=Path,
        default=None,
        help="Project directory to store refds/ references (default: current directory).",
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


def format_upload_notification(refs: list[ReferenceFile]) -> str:
    """Format uploaded absolute paths for terminal display."""
    lines = ["", "Uploaded successfully!", ""]
    lines.extend(str(ref.path) for ref in refs)
    return "\n".join(lines)


def _copy_paths_in_background(payload: str) -> None:
    """Copy uploaded paths to clipboard asynchronously so stalled IPC never delays HTTP."""
    thread = threading.Thread(
        target=copy_text,
        args=(payload,),
        daemon=True,
        name="refdeck-clipboard",
    )
    thread.start()


def _handle_uploaded_files(refs: list[ReferenceFile]) -> None:
    """Print saved absolute paths immediately and copy them to clipboard if enabled."""
    print(format_upload_notification(refs), flush=True)
    if bool(load_user_settings().get("auto_clipboard", True)):
        clipboard_payload = "\n".join(str(ref.path) for ref in refs)
        _copy_paths_in_background(clipboard_payload)


def _handle_renamed_file(old_name: str, ref: ReferenceFile) -> None:
    """Print the new absolute path immediately after a web UI rename."""
    print(f"\nRenamed {old_name} -> {ref.path}", flush=True)
    if bool(load_user_settings().get("auto_clipboard", True)):
        _copy_paths_in_background(str(ref.path))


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


def run_cli(argv: list[str] | None = None) -> int:
    """Execute REFdeck CLI and return exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    target_dir = args.directory if args.directory is not None else Path.cwd()

    try:
        storage = StorageManager(project_dir=target_dir)
    except StorageError as exc:
        print(f"Error: {exc}", file=sys.stderr)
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
            print(
                f"Error: Port {args.port} is already in use on {DEFAULT_HOST}. "
                "Choose another port with --port or omit --port to pick an available port.",
                file=sys.stderr,
            )
        elif exc.errno == errno.EACCES and args.port is not None:
            print(
                f"Error: Permission denied binding to port {args.port} on {DEFAULT_HOST}.",
                file=sys.stderr,
            )
        else:
            print(
                f"Error: Unable to bind local server socket on {DEFAULT_HOST}: {exc}",
                file=sys.stderr,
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
            on_rename=_handle_renamed_file,
            prebound_socket=sock,
        )

        base_url = f"http://{DEFAULT_HOST}:{actual_port}"
        upload_url = f"{base_url}/?token={token}"

        print(f"REFdeck v{__version__}")
        print("")
        print(f"Project: {storage.project_dir}")
        print(f"Storage: {storage.storage_dir}/")
        if gi_result is not None and gi_result.warning:
            print(f"Warning: {gi_result.warning}", file=sys.stderr)
        print("")
        print(f"Server: {base_url}")
        print(f"Upload URL: {upload_url}")
        print("")
        print("Upload page ready!")

        should_open_browser = (not args.no_browser) and bool(
            settings.get("open_browser_default", True)
        )
        if should_open_browser:
            opened = open_browser_url(upload_url)
            if not opened:
                print(
                    "Could not open browser automatically. "
                    "Open the Upload URL above manually."
                )

        print("")
        print("Press Ctrl+C to stop REFdeck.", flush=True)

        serve_until_interrupted(server)
    finally:
        if server is None:
            try:
                sock.close()
            except OSError:
                pass
        storage.cleanup_temp_files()
        print("\nREFdeck stopped.", flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    """Console script entry point for `refdeck`."""
    return run_cli(argv)


if __name__ == "__main__":
    raise SystemExit(main())
