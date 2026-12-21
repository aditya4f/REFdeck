"""Non-destructive environment, storage, security, and connectivity diagnostics."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import importlib.util
import json
import os
from pathlib import Path
import platform
import shutil
import socket
import sys
import time
from typing import Any

from refdeck import __version__
from refdeck.clipboard import detect_clipboard_backend
from refdeck.commands_config import CommandConfigError, load_commands_config
from refdeck.config import (
    ACTIVE_SESSION_TEMP_MIN_AGE_SECONDS,
    AGENT_IGNORE_FILENAME,
    DEFAULT_HOST,
    TEMP_FILE_PREFIX,
    get_settings_path,
    load_user_settings,
)
from refdeck.session import get_active_session, list_all_sessions
from refdeck.storage import StorageError, StorageManager, agent_ignore_verdict
from refdeck.term import TerminalStyle, emit_lines, print_error, print_unexpected_error


@dataclass(frozen=True)
class DiagnosticCheck:
    """Result for one diagnostic probe."""

    name: str
    status: str  # "ok", "warn", "fail"
    detail: str
    hint: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize the check for `refdeck doctor --json`."""
        return {
            "name": self.name,
            "status": self.status,
            "detail": self.detail,
            "hint": self.hint,
        }


def _detect_environment_label() -> str:
    if os.environ.get("TERMUX_VERSION") or os.environ.get("PREFIX", "").startswith(
        "/data/data/com.termux"
    ):
        return f"Termux/Android ({platform.machine()})"
    return f"{platform.system()} ({platform.machine()})"


def _agent_search_check(
    project_root: Path, storage_name: str, *, gitignored: bool, auto_setup: bool
) -> DiagnosticCheck:
    """Report whether references are visible to coding-agent `@` file search."""
    ignore_path = project_root / AGENT_IGNORE_FILENAME
    fix_hint = (
        "added automatically on 'refdeck' startup"
        if auto_setup
        else "turn on Auto .gitignore or add the rules from README to .ignore"
    )
    if ignore_path.is_symlink():
        return DiagnosticCheck(
            "agent search",
            "warn",
            ".ignore is a symbolic link (auto-update skipped)",
            "add the rules from README to .ignore manually",
        )
    verdict = None
    if ignore_path.is_file():
        try:
            verdict = agent_ignore_verdict(
                ignore_path.read_text(encoding="utf-8", errors="replace").splitlines(),
                storage_name,
            )
        except (OSError, ValueError) as exc:
            return DiagnosticCheck(
                "agent search", "warn", f"cannot read .ignore ({exc})", "check permissions"
            )
    if verdict == "already_present":
        return DiagnosticCheck(
            "agent search", "ok", f".ignore re-includes '{storage_name}/' for @ file search"
        )
    if verdict == "skipped_user_rule":
        return DiagnosticCheck(
            "agent search",
            "warn",
            f".ignore hides '{storage_name}/' from coding-agent @ file search",
            "remove that rule from .ignore if agents should list references",
        )
    if gitignored:
        return DiagnosticCheck(
            "agent search",
            "warn",
            f"'{storage_name}/' is gitignored, so coding-agent @ file search hides it",
            fix_hint,
        )
    return DiagnosticCheck(
        "agent search", "ok", f"'{storage_name}/' is not hidden by .gitignore ({fix_hint})"
    )


def collect_diagnostics(
    project_dir: Path,
    *,
    storage_dir_name: str | None = None,
) -> list[DiagnosticCheck]:
    """Run safe diagnostics for REFdeck installation, storage, tools, and server."""
    checks: list[DiagnosticCheck] = []
    settings = load_user_settings()
    storage_name = storage_dir_name or str(settings.get("storage_dir", "refds"))

    # 1. Python version check
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    if sys.version_info >= (3, 10):
        checks.append(
            DiagnosticCheck("python", "ok", f"Python {py_ver} on {_detect_environment_label()}")
        )
    else:
        checks.append(
            DiagnosticCheck(
                "python",
                "fail",
                f"Python {py_ver} (requires 3.10+)",
                "upgrade Python to 3.10 or newer",
            )
        )

    # 2. Optional Pillow status
    has_pil = importlib.util.find_spec("PIL") is not None
    checks.append(
        DiagnosticCheck(
            "image-validator",
            "ok",
            "pure-Python + Pillow defense-in-depth" if has_pil else "pure-Python validator active (zero native deps)",
        )
    )

    # 3. Command config
    try:
        cmd_cfg = load_commands_config()
        src = str(cmd_cfg.source_path) if cmd_cfg.source_path else "built-in defaults"
        checks.append(DiagnosticCheck("commands", "ok", f"loaded ({src})"))
    except CommandConfigError as exc:
        checks.append(
            DiagnosticCheck(
                "commands",
                "fail",
                str(exc),
                "fix commands.toml or run 'rdconfig commands'",
            )
        )

    # 4. Project & storage check (non-mutating when storage doesn't exist yet)
    try:
        resolved_proj = project_dir.resolve(strict=True)
    except OSError:
        checks.append(
            DiagnosticCheck(
                "project",
                "fail",
                f"directory does not exist: {project_dir}",
                "verify working directory or pass --directory",
            )
        )
        resolved_proj = None

    if resolved_proj is not None:
        if not resolved_proj.is_dir():
            checks.append(DiagnosticCheck("project", "fail", f"not a directory: {resolved_proj}"))
        elif not os.access(resolved_proj, os.W_OK | os.X_OK):
            checks.append(
                DiagnosticCheck(
                    "project",
                    "fail",
                    f"not writable: {resolved_proj}",
                    "check filesystem permissions (or run 'termux-setup-storage' for shared Android folders)",
                )
            )
        else:
            checks.append(DiagnosticCheck("project", "ok", str(resolved_proj)))

        storage_path = resolved_proj / storage_name
        if storage_path.is_symlink():
            checks.append(
                DiagnosticCheck(
                    "storage",
                    "fail",
                    f"symlinked storage directory is disallowed: {storage_path}",
                    f"replace symlink '{storage_name}' with a regular directory",
                )
            )
        elif storage_path.exists():
            try:
                # Diagnostics are non-destructive: no probe writes or temp sweeps.
                mgr = StorageManager(resolved_proj, storage_dir_name=storage_name, read_only=True)
                refs = mgr.list_references()
                groups = mgr.list_groups()
                # Temp files of an in-flight upload on a running server are not leftovers.
                server_active = get_active_session(resolved_proj, cleanup_stale=False) is not None
                min_age = ACTIVE_SESSION_TEMP_MIN_AGE_SECONDS if server_active else 0
                now = time.time()
                abandoned = []
                for p in mgr.storage_dir.iterdir():
                    if not p.name.startswith(TEMP_FILE_PREFIX):
                        continue
                    try:
                        if min_age and now - p.lstat().st_mtime < min_age:
                            continue
                    except OSError:
                        continue
                    abandoned.append(p)
                grp_note = f", {len(groups)} group(s)" if groups else ""
                if os.access(mgr.storage_dir, os.W_OK):
                    checks.append(
                        DiagnosticCheck(
                            "storage",
                            "ok",
                            f"{mgr.storage_dir}/ ({len(refs)} reference(s){grp_note})",
                        )
                    )
                else:
                    checks.append(
                        DiagnosticCheck(
                            "storage",
                            "fail",
                            f"{mgr.storage_dir}/ is not writable ({len(refs)} reference(s){grp_note})",
                            "ensure storage directory is writable",
                        )
                    )
                if abandoned:
                    checks.append(
                        DiagnosticCheck(
                            "temp-files",
                            "warn",
                            f"{len(abandoned)} leftover temp file(s) in {storage_name}/",
                            "run 'refdeck clean --temps' to remove stale temp files",
                        )
                    )
            except StorageError as exc:
                checks.append(
                    DiagnosticCheck(
                        "storage",
                        "fail",
                        str(exc),
                        "ensure storage directory is writable",
                    )
                )
        else:
            checks.append(
                DiagnosticCheck(
                    "storage",
                    "ok",
                    f"{storage_path}/ (will be created on first launch)",
                )
            )

        # 5. .gitignore inspection
        gi_path = resolved_proj / ".gitignore"
        gi_content: str | None = None
        gi_read_error: OSError | None = None
        if not gi_path.is_symlink() and gi_path.is_file():
            try:
                gi_content = gi_path.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                gi_read_error = exc

        if gi_path.is_symlink():
            checks.append(
                DiagnosticCheck(
                    "gitignore",
                    "warn",
                    ".gitignore is a symbolic link (auto-update skipped)",
                    f"add '{storage_name}/' manually",
                )
            )
        elif gi_read_error is not None:
            checks.append(
                DiagnosticCheck(
                    "gitignore",
                    "warn",
                    f"cannot read .gitignore ({gi_read_error.strerror or gi_read_error})",
                    f"check permissions or add '{storage_name}/' manually",
                )
            )
        elif gi_content is not None:
            entries = {line.strip().strip("/") for line in gi_content.splitlines() if line.strip() and not line.strip().startswith("#")}
            if storage_name in entries:
                checks.append(DiagnosticCheck("gitignore", "ok", f"lists '{storage_name}/'"))
            else:
                checks.append(
                    DiagnosticCheck(
                        "gitignore",
                        "warn",
                        f"'{storage_name}/' not present yet",
                        "will be added automatically on 'refdeck' startup",
                    )
                )
        else:
            checks.append(
                DiagnosticCheck("gitignore", "ok", "not present yet (created automatically on launch)")
            )

        # 6. Coding-agent "@" file search honours .gitignore; .ignore re-includes refds/.
        checks.append(
            _agent_search_check(
                resolved_proj,
                storage_name,
                gitignored=gi_content is not None
                and storage_name
                in {
                    line.strip().strip("/")
                    for line in gi_content.splitlines()
                    if line.strip() and not line.strip().startswith("#")
                },
                auto_setup=bool(settings.get("auto_gitignore", True)),
            )
        )

    # 7. Clipboard check
    clip_backend, clip_detail = detect_clipboard_backend()
    if clip_backend:
        checks.append(DiagnosticCheck("clipboard", "ok", f"{clip_backend} ({clip_detail})"))
    else:
        checks.append(
            DiagnosticCheck(
                "clipboard",
                "warn",
                f"unavailable ({clip_detail})",
                "on Termux run 'pkg install termux-api'; CLI always prints paths cleanly as fallback",
            )
        )

    # 7. Browser / SSH check
    if os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_CLIENT") or os.environ.get("SSH_TTY"):
        checks.append(
            DiagnosticCheck(
                "browser",
                "ok",
                "SSH session detected (auto-open disabled; use ssh -L port forwarding)",
            )
        )
    elif shutil.which("termux-open-url"):
        checks.append(DiagnosticCheck("browser", "ok", "termux-open-url available"))
    else:
        checks.append(DiagnosticCheck("browser", "ok", "standard Python webbrowser module"))

    # 8. Localhost bind check
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((DEFAULT_HOST, 0))
        checks.append(DiagnosticCheck("network", "ok", f"can bind loopback {DEFAULT_HOST}"))
    except OSError as exc:
        checks.append(
            DiagnosticCheck(
                "network",
                "fail",
                f"cannot bind {DEFAULT_HOST}: {exc}",
                "check loopback interface permissions",
            )
        )
    finally:
        sock.close()

    # 9. Session check
    if resolved_proj is not None:
        active = get_active_session(resolved_proj, cleanup_stale=False)
        all_active, all_stale = list_all_sessions(cleanup_stale=False)
        if active is not None:
            checks.append(
                DiagnosticCheck(
                    "session",
                    "ok",
                    f"active server for this project on {active.host}:{active.port} (PID {active.pid})",
                )
            )
        elif all_stale:
            checks.append(
                DiagnosticCheck(
                    "session",
                    "warn",
                    f"{len(all_stale)} stale session file(s) detected",
                    "automatically cleaned when running 'refdeck status' or starting server",
                )
            )
        else:
            checks.append(
                DiagnosticCheck(
                    "session",
                    "ok",
                    f"no active server in this project ({len(all_active)} running elsewhere)",
                )
            )

    return checks


def run_doctor(argv: list[str] | None = None) -> int:
    """Run REFdeck diagnostics and print clear report."""
    parser = argparse.ArgumentParser(
        prog="refdeck doctor",
        description="Diagnose Python, installation, storage, clipboard, browser, and server health.",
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
        help="Storage directory name override (default: configured setting).",
    )
    parser.add_argument("--json", action="store_true", help="Output report as JSON.")
    parser.add_argument("-v", "--verbose", action="store_true", help="Show extra config path info.")
    args = parser.parse_args(argv)

    target_dir = args.directory if args.directory is not None else Path.cwd()
    try:
        checks = collect_diagnostics(target_dir, storage_dir_name=args.storage)
    except Exception as exc:
        print_unexpected_error(exc, verbose=bool(args.verbose))
        return 1

    has_fail = any(c.status == "fail" for c in checks)

    if args.json:
        print(
            json.dumps(
                {
                    "version": __version__,
                    "healthy": not has_fail,
                    "settings_path": str(get_settings_path()),
                    "checks": [c.to_dict() for c in checks],
                },
                indent=2,
            )
        )
        return 1 if has_fail else 0

    style = TerminalStyle(sys.stdout)
    lines = [style.bold(f"REFdeck doctor (v{__version__})"), ""]
    if args.verbose:
        lines.append(f"  {style.dim('Settings')}  {get_settings_path()}")
        lines.append("")

    for chk in checks:
        if chk.status == "ok":
            badge = style.green("ok  ")
        elif chk.status == "warn":
            badge = style.yellow("warn")
        else:
            badge = style.red("fail")
        lines.append(f"  {badge}  {style.bold(chk.name.ljust(16))}  {chk.detail}")
        if chk.hint:
            lines.append(f"        {style.dim('hint: ' + chk.hint)}")

    lines.append("")
    if has_fail:
        emit_lines(lines)
        print_error("one or more diagnostic checks failed", hint="address the items marked 'fail' above")
        return 1
    lines.append(style.green("All critical checks passed."))
    emit_lines(lines)
    return 0
