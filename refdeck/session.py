"""Per-project REFdeck session registry for instance detection, status, and open."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import time
from typing import Any

from refdeck.config import get_user_config_dir


@dataclass(frozen=True)
class SessionRecord:
    """Metadata describing an active REFdeck server session for one project."""

    pid: int
    project_dir: str
    storage_dir: str
    host: str
    port: int
    url: str
    started_at: float
    version: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize the record as stored in the session JSON file."""
        return {
            "pid": self.pid,
            "project_dir": self.project_dir,
            "storage_dir": self.storage_dir,
            "host": self.host,
            "port": self.port,
            "url": self.url,
            "started_at": self.started_at,
            "version": self.version,
        }


def get_sessions_dir() -> Path:
    """Return user-private directory holding per-project session descriptors."""
    return get_user_config_dir() / "sessions"


def _project_key(project_dir: Path) -> str:
    resolved = str(project_dir.resolve())
    return hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:16]


def session_file_for_project(project_dir: Path) -> Path:
    """Return deterministic session file path for `project_dir`."""
    return get_sessions_dir() / f"{_project_key(project_dir)}.json"


def is_process_alive(pid: int) -> bool:
    """Check cleanly whether OS process `pid` currently exists."""
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            handle = kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                return False
            try:
                exit_code = ctypes.c_uint32()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return exit_code.value == 259  # STILL_ACTIVE
                return True
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False

    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def is_port_reachable(host: str, port: int, timeout: float = 0.25) -> bool:
    """Verify whether local REFdeck TCP socket is actively accepting connections."""
    if port <= 0:
        return False
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _load_session_file(path: Path) -> SessionRecord | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    try:
        return SessionRecord(
            pid=int(raw["pid"]),
            project_dir=str(raw["project_dir"]),
            storage_dir=str(raw["storage_dir"]),
            host=str(raw["host"]),
            port=int(raw["port"]),
            url=str(raw["url"]),
            started_at=float(raw["started_at"]),
            version=str(raw.get("version", "")),
        )
    except (KeyError, TypeError, ValueError):
        return None


def write_session_record(record: SessionRecord) -> Path:
    """Persist an active session record with restrictive permissions (0600)."""
    sessions_dir = get_sessions_dir()
    sessions_dir.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            os.chmod(sessions_dir, 0o700)
        except OSError:
            pass

    target = session_file_for_project(Path(record.project_dir))
    tmp = sessions_dir / f".session_tmp_{secrets.token_hex(6)}.json"
    payload = json.dumps(record.to_dict(), indent=2).encode("utf-8")

    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(tmp, flags, 0o600)
    try:
        os.write(fd, payload)
    finally:
        os.close(fd)
    os.replace(tmp, target)
    return target


def remove_session_record(project_dir: Path, *, expected_pid: int | None = None) -> bool:
    """Remove the stored session file if present (optionally guarding expected PID)."""
    target = session_file_for_project(project_dir)
    if expected_pid is not None:
        rec = _load_session_file(target)
        if rec is not None and rec.pid != expected_pid:
            return False
    try:
        target.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def get_active_session(
    project_dir: Path,
    *,
    cleanup_stale: bool = True,
) -> SessionRecord | None:
    """Return active verified session for `project_dir`, cleaning up dead sessions."""
    target = session_file_for_project(project_dir)
    rec = _load_session_file(target)
    if rec is None:
        return None

    if is_process_alive(rec.pid) and is_port_reachable(rec.host, rec.port):
        return rec

    if cleanup_stale:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
    return None


def list_all_sessions(*, cleanup_stale: bool = False) -> tuple[list[SessionRecord], list[SessionRecord]]:
    """Inspect all tracked session records, returning (active, stale) lists."""
    sessions_dir = get_sessions_dir()
    if not sessions_dir.is_dir():
        return ([], [])

    active: list[SessionRecord] = []
    stale: list[SessionRecord] = []
    for path in sorted(sessions_dir.glob("*.json")):
        if path.name.startswith("."):
            continue
        rec = _load_session_file(path)
        if rec is None:
            if cleanup_stale:
                path.unlink(missing_ok=True)
            continue
        if is_process_alive(rec.pid) and is_port_reachable(rec.host, rec.port):
            active.append(rec)
        else:
            stale.append(rec)
            if cleanup_stale:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
    return (active, stale)


def build_session_record(
    *,
    project_dir: Path,
    storage_dir: Path,
    host: str,
    port: int,
    url: str,
    version: str,
) -> SessionRecord:
    """Construct a SessionRecord for the current process."""
    return SessionRecord(
        pid=os.getpid(),
        project_dir=str(project_dir.resolve()),
        storage_dir=str(storage_dir.resolve()),
        host=host,
        port=port,
        url=url,
        started_at=time.time(),
        version=version,
    )
