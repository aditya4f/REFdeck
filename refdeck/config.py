"""Configuration defaults, constants, and persistent user settings for REFdeck."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import json
import os
from pathlib import Path
import re
import secrets
import threading
from typing import Any


STORAGE_DIR_NAME = "refds"
GITIGNORE_FILENAME = ".gitignore"
GITIGNORE_ENTRY = "refds/"
# Read by ripgrep-style file search (coding-agent "@" autocomplete), never by Git.
AGENT_IGNORE_FILENAME = ".ignore"
DEFAULT_HOST = "127.0.0.1"

DEFAULT_MAX_FILE_SIZE_MB = 15
MIN_FILE_SIZE_MB = 1
MAX_FILE_SIZE_MB = 100

DEFAULT_MAX_FILES_PER_REQUEST = 20
MIN_FILES_PER_REQUEST = 1
MAX_FILES_PER_REQUEST = 50

DEFAULT_MAX_IMAGE_WIDTH = 16384
DEFAULT_MAX_IMAGE_HEIGHT = 16384
DEFAULT_MAX_IMAGE_PIXELS = 90_000_000  # 90 MP supports 48-64 MP photos while blocking bombs
DEFAULT_MAX_CONCURRENT_UPLOADS = 4
DEFAULT_REQUEST_TIMEOUT_SECONDS = 60
DEFAULT_MAX_ZIP_ENTRIES = 25
DEFAULT_MAX_ZIP_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
DEFAULT_MAX_SVG_SIZE_BYTES = 2 * 1024 * 1024
DEFAULT_MAX_TEXT_PREVIEW_BYTES = 256 * 1024
DEFAULT_TEMP_ABANDONED_AGE_SECONDS = 3600
# While a server is running for the project, explicit temp cleanup only removes
# temp files untouched for this long so in-flight uploads are never deleted.
ACTIVE_SESSION_TEMP_MIN_AGE_SECONDS = 600
UPLOAD_READ_CHUNK_SIZE = 64 * 1024  # 64 KB streaming chunks
MULTIPART_OVERHEAD_BYTES = 2 * 1024 * 1024  # 2 MB margin for multipart headers

TEMP_FILE_PREFIX = ".refdeck_tmp_"

SUPPORTED_EXTENSIONS_GROUP = r"(?:png|jpg|webp|gif|bmp|svg|pdf|txt|md)"
GROUP_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$")
STORAGE_DIR_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,48}$")

# Device names Windows refuses as file stems (case-insensitive), e.g. "con.png".
WINDOWS_RESERVED_STEMS = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)

# Canonical extensions and MIME types mapped from validated binary/structural format.
FORMAT_TO_EXTENSION: dict[str, str] = {
    "PNG": ".png",
    "JPEG": ".jpg",
    "WEBP": ".webp",
    "GIF": ".gif",
    "BMP": ".bmp",
    "SVG": ".svg",
    "PDF": ".pdf",
    "TXT": ".txt",
    "MD": ".md",
}

FORMAT_TO_MIME: dict[str, str] = {
    "PNG": "image/png",
    "JPEG": "image/jpeg",
    "WEBP": "image/webp",
    "GIF": "image/gif",
    "BMP": "image/bmp",
    "SVG": "image/svg+xml",
    "PDF": "application/pdf",
    "TXT": "text/plain; charset=utf-8",
    "MD": "text/markdown; charset=utf-8",
}

PREVIEWABLE_IMAGE_FORMATS = frozenset({"PNG", "JPEG", "WEBP", "GIF", "BMP", "SVG"})

ACCEPT_MIME_TYPES = (
    "image/png,image/jpeg,image/webp,image/gif,image/bmp,"
    "image/svg+xml,application/pdf,text/plain,text/markdown,"
    "application/zip,.svg,.pdf,.txt,.md,.zip"
)

# Strictly match REFdeck sequential filenames (ref1.png, ref2.pdf, ...).
REFERENCE_FILENAME_RE = re.compile(
    rf"^ref([1-9][0-9]*)\.{SUPPORTED_EXTENSIONS_GROUP}$"
)
# Strictly match all REFdeck-managed filenames (sequential or safe preserved names).
MANAGED_FILENAME_RE = re.compile(
    rf"^[A-Za-z0-9][A-Za-z0-9_-]{{0,99}}\.{SUPPORTED_EXTENSIONS_GROUP}$"
)
OCCUPIED_INDEX_RE = re.compile(r"^ref([1-9][0-9]*)\.")

DEFAULT_USER_SETTINGS: dict[str, Any] = {
    "rename_enabled": True,
    "auto_clipboard": True,
    "auto_gitignore": True,
    "open_browser_default": True,
    "detect_duplicates": False,
    "storage_dir": STORAGE_DIR_NAME,
    "max_file_size_mb": DEFAULT_MAX_FILE_SIZE_MB,
    "max_files_per_request": DEFAULT_MAX_FILES_PER_REQUEST,
}


# Serializes read-merge-write of settings.json across server request threads.
_SETTINGS_WRITE_LOCK = threading.Lock()


class ConfigError(Exception):
    """Base error for REFdeck configuration handling."""


def get_user_config_dir() -> Path:
    """Return user-level REFdeck configuration directory across POSIX, Termux, and Windows."""
    override_dir = os.environ.get("REFDECK_CONFIG_DIR", "").strip()
    if override_dir:
        return Path(override_dir).expanduser()
    if os.name == "nt":
        app_data = os.environ.get("APPDATA", "").strip()
        if app_data:
            return Path(app_data) / "refdeck"
    xdg_config = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg_config).expanduser() if xdg_config else Path.home() / ".config"
    return base / "refdeck"


def get_settings_path() -> Path:
    """Return the user-level REFdeck settings file path."""
    return get_user_config_dir() / "settings.json"


def validate_storage_dir_name(raw_name: str) -> str:
    """Validate a safe configurable storage folder name inside project_dir."""
    if not isinstance(raw_name, str):
        raise ValueError("storage_dir must be a string.")
    cleaned = raw_name.strip()
    if (
        not cleaned
        or cleaned in (".", "..", ".git")
        or "/" in cleaned
        or "\\" in cleaned
        or "\x00" in cleaned
        or STORAGE_DIR_NAME_RE.fullmatch(cleaned) is None
    ):
        raise ValueError(
            "storage_dir must be a simple folder name (letters, digits, '.', '_', '-') and cannot be '.', '..' or '.git'."
        )
    return cleaned


def _normalize_settings(raw: dict[str, Any]) -> dict[str, Any]:
    """Sanitize persisted settings dictionary against safe bounds and types."""
    settings = dict(DEFAULT_USER_SETTINGS)

    for bool_key in (
        "rename_enabled",
        "auto_clipboard",
        "auto_gitignore",
        "open_browser_default",
        "detect_duplicates",
    ):
        val = raw.get(bool_key)
        if isinstance(val, bool):
            settings[bool_key] = val

    storage_val = raw.get("storage_dir")
    if isinstance(storage_val, str):
        try:
            settings["storage_dir"] = validate_storage_dir_name(storage_val)
        except ValueError:
            pass

    max_mb = raw.get("max_file_size_mb")
    if isinstance(max_mb, int) and not isinstance(max_mb, bool):
        settings["max_file_size_mb"] = max(MIN_FILE_SIZE_MB, min(MAX_FILE_SIZE_MB, max_mb))

    max_files = raw.get("max_files_per_request")
    if isinstance(max_files, int) and not isinstance(max_files, bool):
        settings["max_files_per_request"] = max(
            MIN_FILES_PER_REQUEST, min(MAX_FILES_PER_REQUEST, max_files)
        )

    return settings


def load_user_settings() -> dict[str, Any]:
    """Load persisted REFdeck settings merged with safe defaults."""
    settings_path = get_settings_path()
    try:
        raw_text = settings_path.read_text(encoding="utf-8")
        data = json.loads(raw_text)
    except (FileNotFoundError, OSError, json.JSONDecodeError, ValueError):
        return dict(DEFAULT_USER_SETTINGS)
    if not isinstance(data, dict):
        return dict(DEFAULT_USER_SETTINGS)
    return _normalize_settings(data)


def save_user_settings(updates: dict[str, Any]) -> dict[str, Any]:
    """Validate, merge, and atomically persist REFdeck user settings."""
    with _SETTINGS_WRITE_LOCK:
        return _save_user_settings_locked(updates)


def _save_user_settings_locked(updates: dict[str, Any]) -> dict[str, Any]:
    current = load_user_settings()
    merged = dict(current)

    for key, val in updates.items():
        if key not in DEFAULT_USER_SETTINGS:
            raise ValueError(f"Unknown setting: {key}")
        if key in (
            "rename_enabled",
            "auto_clipboard",
            "auto_gitignore",
            "open_browser_default",
            "detect_duplicates",
        ):
            if not isinstance(val, bool):
                raise ValueError(f"Setting '{key}' must be a boolean.")
            merged[key] = val
        elif key == "storage_dir":
            merged[key] = validate_storage_dir_name(val)
        elif key == "max_file_size_mb":
            if not isinstance(val, int) or isinstance(val, bool):
                raise ValueError("max_file_size_mb must be an integer.")
            if not (MIN_FILE_SIZE_MB <= val <= MAX_FILE_SIZE_MB):
                raise ValueError(
                    f"max_file_size_mb must be between {MIN_FILE_SIZE_MB} and {MAX_FILE_SIZE_MB}."
                )
            merged[key] = val
        elif key == "max_files_per_request":
            if not isinstance(val, int) or isinstance(val, bool):
                raise ValueError("max_files_per_request must be an integer.")
            if not (MIN_FILES_PER_REQUEST <= val <= MAX_FILES_PER_REQUEST):
                raise ValueError(
                    f"max_files_per_request must be between {MIN_FILES_PER_REQUEST} and {MAX_FILES_PER_REQUEST}."
                )
            merged[key] = val

    settings_path = get_settings_path()
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = settings_path.parent / f".settings_tmp_{secrets.token_hex(6)}.json"
    payload = (json.dumps(merged, indent=2) + "\n").encode("utf-8")
    # Same pattern as session records: a fresh owner-only (0600) temp file that is
    # never opened through a pre-existing file or symlink, then renamed into place.
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    # If this open fails nothing was created, so there is nothing of ours to clean up.
    fd = os.open(tmp_path, flags, 0o600)
    try:
        try:
            os.write(fd, payload)
        finally:
            os.close(fd)
        os.replace(tmp_path, settings_path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return merged


def reset_user_settings() -> dict[str, Any]:
    """Reset persisted user settings back to safe defaults."""
    return save_user_settings(dict(DEFAULT_USER_SETTINGS))


def get_rename_enabled() -> bool:
    """Return whether smart filename renaming is enabled (defaults to True / ON)."""
    return bool(load_user_settings()["rename_enabled"])


def set_rename_enabled(enabled: bool) -> Path:
    """Persist smart filename rename setting atomically and return settings path."""
    save_user_settings({"rename_enabled": bool(enabled)})
    return get_settings_path()


@dataclass(frozen=True)
class RefdeckConfig:
    """Runtime configuration for a REFdeck server session."""

    project_dir: Path
    port: int
    token: str
    host: str = DEFAULT_HOST
    storage_dir_name: str = STORAGE_DIR_NAME
    max_file_size_bytes: int | None = None
    max_files_per_request: int | None = None
    max_image_width: int = DEFAULT_MAX_IMAGE_WIDTH
    max_image_height: int = DEFAULT_MAX_IMAGE_HEIGHT
    max_image_pixels: int = DEFAULT_MAX_IMAGE_PIXELS
    max_concurrent_uploads: int = DEFAULT_MAX_CONCURRENT_UPLOADS
    request_timeout_seconds: int = DEFAULT_REQUEST_TIMEOUT_SECONDS
    max_zip_entries: int = DEFAULT_MAX_ZIP_ENTRIES
    max_zip_uncompressed_bytes: int = DEFAULT_MAX_ZIP_UNCOMPRESSED_BYTES
    max_svg_size_bytes: int = DEFAULT_MAX_SVG_SIZE_BYTES
    rename_enabled: bool | None = None
    detect_duplicates: bool | None = None
    allowed_formats: frozenset[str] = field(
        default_factory=lambda: frozenset(FORMAT_TO_EXTENSION.keys())
    )

    @property
    def effective_max_file_size_bytes(self) -> int:
        """Return pinned limit or live user setting in bytes."""
        if self.max_file_size_bytes is not None:
            return self.max_file_size_bytes
        return int(load_user_settings()["max_file_size_mb"]) * 1024 * 1024

    @property
    def effective_max_files_per_request(self) -> int:
        """Return pinned batch file count or live user setting."""
        if self.max_files_per_request is not None:
            return self.max_files_per_request
        return int(load_user_settings()["max_files_per_request"])

    def pinned(self) -> "RefdeckConfig":
        """Return a copy with live user-setting limits snapshotted once.

        `effective_*` limits re-read settings.json on every access; pinning them
        per request keeps the parser and validators consistent and avoids
        repeated disk reads (e.g. once per PNG chunk).
        """
        if self.max_file_size_bytes is not None and self.max_files_per_request is not None:
            return self
        return replace(
            self,
            max_file_size_bytes=self.effective_max_file_size_bytes,
            max_files_per_request=self.effective_max_files_per_request,
        )

    @property
    def max_request_bytes(self) -> int:
        """Maximum allowed HTTP request payload size for batch uploads."""
        return (
            self.effective_max_files_per_request * self.effective_max_file_size_bytes
            + MULTIPART_OVERHEAD_BYTES
        )

    @property
    def origin(self) -> str:
        """Exact local HTTP origin for this session."""
        return f"http://{self.host}:{self.port}"
