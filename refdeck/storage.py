"""Safe file storage, groups, sequential naming, and .gitignore management."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import errno
import hashlib
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import threading
import time
from typing import Callable, Iterator, Literal

from refdeck.config import (
    AGENT_IGNORE_FILENAME,
    DEFAULT_TEMP_ABANDONED_AGE_SECONDS,
    FORMAT_TO_EXTENSION,
    GITIGNORE_ENTRY,
    GITIGNORE_FILENAME,
    GROUP_NAME_RE,
    MANAGED_FILENAME_RE,
    OCCUPIED_INDEX_RE,
    PREVIEWABLE_IMAGE_FORMATS,
    REFERENCE_FILENAME_RE,
    STORAGE_DIR_NAME,
    TEMP_FILE_PREFIX,
    UPLOAD_READ_CHUNK_SIZE,
    WINDOWS_RESERVED_STEMS,
    validate_storage_dir_name,
)

_KNOWN_FILE_EXTENSIONS = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".gif",
        ".bmp",
        ".svg",
        ".tif",
        ".tiff",
        ".ico",
        ".heic",
        ".avif",
        ".zip",
        ".tar",
        ".gz",
        ".bz2",
        ".xz",
        ".rar",
        ".7z",
        ".exe",
        ".bat",
        ".cmd",
        ".ps1",
        ".sh",
        ".py",
        ".js",
        ".html",
        ".css",
        ".json",
        ".txt",
        ".md",
        ".pdf",
    }
)

_EXT_TO_FORMAT: dict[str, str] = {ext: fmt for fmt, ext in FORMAT_TO_EXTENSION.items()}

# Capture the process umask once at import (os.umask is not thread-safe to query
# later). Committed references get the same mode whether they are hard-linked
# from a 0600 temp file or copied with O_CREAT 0o644.
_PROCESS_UMASK = os.umask(0)
os.umask(_PROCESS_UMASK)
_REFERENCE_FILE_MODE = 0o644 & ~_PROCESS_UMASK
_ALLOWED_RENAME_STEM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _-]{0,99}$")

_LINK_FALLBACK_ERRNOS = frozenset(
    err
    for err in (
        getattr(errno, "EPERM", None),
        getattr(errno, "ENOTSUP", None),
        getattr(errno, "EOPNOTSUPP", None),
        getattr(errno, "ENOSYS", None),
        getattr(errno, "EXDEV", None),
        getattr(errno, "EACCES", None),
    )
    if err is not None
)


class StorageError(Exception):
    """Base error for REFdeck storage operations."""


class StorageSecurityError(StorageError):
    """Raised when a path or filesystem condition violates security invariants."""


class StorageUnavailableError(StorageError):
    """Raised when the project or storage directory is inaccessible or read-only."""


class StorageFullError(StorageError):
    """Raised when disk space is exhausted during storage operations."""


class ReferenceNotFoundError(StorageError):
    """Raised when a requested reference file does not exist."""


class ReferenceConflictError(StorageError):
    """Raised when renaming or moving would collide with an existing reference file."""


class InvalidReferenceNameError(StorageSecurityError):
    """Raised when a reference filename or group fails strict validation."""


@dataclass(frozen=True)
class ReferenceFile:
    """Metadata describing a single stored reference file."""

    name: str
    index: int | None
    relative_path: str
    path: Path
    size_bytes: int
    modified_at: float
    group: str = ""
    fmt: str = ""

    @property
    def ref_key(self) -> str:
        """Group-scoped identifier (`name` or `group/name`)."""
        return f"{self.group}/{self.name}" if self.group else self.name

    @property
    def markdown_link(self) -> str:
        """Project-relative Markdown snippet: an image embed for images, a link otherwise."""
        if self.fmt in PREVIEWABLE_IMAGE_FORMATS:
            return f"![{Path(self.name).stem}]({self.relative_path})"
        return f"[{self.name}]({self.relative_path})"


@dataclass(frozen=True)
class GitignoreResult:
    """Outcome of ensuring the storage directory is present in `.gitignore`."""

    status: Literal[
        "created",
        "updated",
        "already_present",
        "skipped_readonly",
        "skipped_error",
        "skipped_user_rule",
    ]
    path: Path
    warning: str | None = None


def infer_format_from_filename(filename: str) -> str:
    """Infer REFdeck format label from a validated managed filename."""
    dot = filename.rfind(".")
    if dot == -1:
        return ""
    return _EXT_TO_FORMAT.get(filename[dot:].lower(), "")


def compute_file_sha256(file_path: Path) -> str:
    """Compute SHA-256 hex digest in bounded chunks without loading large files into RAM."""
    digest = hashlib.sha256()
    with open(file_path, "rb") as fh:
        while True:
            chunk = fh.read(UPLOAD_READ_CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _is_posix_readonly_mode(mode: int) -> bool:
    return (stat.S_IMODE(mode) & 0o222) == 0


def _is_writable_path(path: Path, st_mode: int) -> bool:
    if not os.access(path, os.W_OK):
        return False
    if hasattr(os, "geteuid") and os.geteuid() == 0 and _is_posix_readonly_mode(st_mode):
        return False
    return True


def _supports_dir_fd() -> bool:
    return (
        os.name == "posix"
        and hasattr(os, "O_DIRECTORY")
        and hasattr(os, "O_NOFOLLOW")
        and os.open in os.supports_dir_fd
        and os.unlink in os.supports_dir_fd
        and os.stat in os.supports_dir_fd
    )


def validate_group_name(group: str | None) -> str:
    """Validate and normalize an optional logical reference group name (`''` for root)."""
    if group is None:
        return ""
    cleaned = group.strip()
    if not cleaned or cleaned.lower() == "default":
        return ""
    if "\x00" in cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise InvalidReferenceNameError("Invalid group name.")
    if cleaned.lower() in WINDOWS_RESERVED_STEMS or cleaned.lower().startswith("refdeck_tmp"):
        raise InvalidReferenceNameError("Invalid group name.")
    if GROUP_NAME_RE.fullmatch(cleaned) is None:
        raise InvalidReferenceNameError(
            "Group name must start with a letter/digit and use only letters, digits, '-' or '_' (max 48 chars)."
        )
    return cleaned


def validate_reference_filename(filename: str) -> int:
    """Validate a strict sequential `refN.ext` filename and return its index."""
    if not filename or "\x00" in filename or "/" in filename or "\\" in filename:
        raise InvalidReferenceNameError("Invalid reference filename.")
    match = REFERENCE_FILENAME_RE.fullmatch(filename)
    if match is None:
        raise InvalidReferenceNameError("Invalid reference filename.")
    return int(match.group(1))


def validate_managed_filename(filename: str) -> int | None:
    """Validate any REFdeck-managed filename and return sequential index if `refN.ext`."""
    if not filename or "\x00" in filename or "/" in filename or "\\" in filename:
        raise InvalidReferenceNameError("Invalid reference filename.")
    if MANAGED_FILENAME_RE.fullmatch(filename) is None:
        raise InvalidReferenceNameError("Invalid reference filename.")
    stem = filename.rsplit(".", 1)[0]
    if re.fullmatch(r"ref0[0-9]*", stem):
        raise InvalidReferenceNameError("Invalid reference filename.")
    ref_match = REFERENCE_FILENAME_RE.fullmatch(filename)
    return int(ref_match.group(1)) if ref_match is not None else None


def split_ref_key(ref_key: str) -> tuple[str, str]:
    """Parse and validate a group-scoped reference key (`name` or `group/name`)."""
    if not ref_key or "\x00" in ref_key or "\\" in ref_key or ".." in ref_key:
        raise InvalidReferenceNameError("Invalid reference identifier.")
    if ref_key.startswith("/") or ref_key.endswith("/"):
        raise InvalidReferenceNameError("Invalid reference identifier.")
    if "/" in ref_key:
        parts = ref_key.split("/")
        if len(parts) != 2 or not parts[0].strip():
            raise InvalidReferenceNameError("Invalid reference identifier.")
        group = validate_group_name(parts[0])
        if not group:
            raise InvalidReferenceNameError("Invalid reference identifier.")
        validate_managed_filename(parts[1])
        return group, parts[1]
    validate_managed_filename(ref_key)
    return "", ref_key


def resolve_rename_target(old_name: str, new_name: str) -> str:
    """Validate and sanitize a new filename while strictly preserving original extension."""
    _, base_old = split_ref_key(old_name)
    if not isinstance(new_name, str):
        raise InvalidReferenceNameError("Target filename must be text.")

    raw = new_name.strip()
    if not raw or len(raw) > 120:
        raise InvalidReferenceNameError("Target filename must be between 1 and 120 characters.")

    if "\x00" in raw or "/" in raw or "\\" in raw or ".." in raw or raw.startswith("."):
        raise InvalidReferenceNameError("Target filename contains forbidden path characters.")

    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise InvalidReferenceNameError("Target filename contains invalid control characters.")

    orig_ext = "." + base_old.rsplit(".", 1)[1].lower()
    lowered = raw.lower()
    if lowered.endswith(orig_ext):
        stem_input = raw[: -len(orig_ext)]
    elif orig_ext == ".jpg" and lowered.endswith(".jpeg"):
        stem_input = raw[: -len(".jpeg")]
    else:
        if "." in raw:
            suffix = raw[raw.rfind(".") :].lower()
            if suffix in _KNOWN_FILE_EXTENSIONS:
                raise InvalidReferenceNameError(
                    f"Original file extension '{orig_ext}' must be preserved."
                )
        stem_input = raw

    if not stem_input or _ALLOWED_RENAME_STEM_RE.fullmatch(stem_input) is None:
        raise InvalidReferenceNameError(
            "Filename may only contain letters, numbers, spaces, hyphens, and underscores."
        )

    cleaned_stem = re.sub(r"[ ]+", "_", stem_input.strip())
    cleaned_stem = re.sub(r"_+", "_", cleaned_stem).strip("_-")
    if not cleaned_stem or not cleaned_stem[0].isalnum():
        raise InvalidReferenceNameError("Filename must start with a letter or digit.")
    if len(cleaned_stem) > 100:
        raise InvalidReferenceNameError("Filename must be 100 characters or fewer.")
    if cleaned_stem.lower() in WINDOWS_RESERVED_STEMS:
        raise InvalidReferenceNameError("Filename uses a reserved system name.")

    target_name = f"{cleaned_stem}{orig_ext}"
    validate_managed_filename(target_name)
    return target_name


def _ensure_lines_in_ignore_file(
    ignore_path: Path,
    *,
    manual_rule: str,
    inspect: Callable[[list[str]], str | None],
    addition_lines: list[str],
    user_rule_warning: str | None = None,
) -> GitignoreResult:
    """Append `addition_lines` to an ignore file unless `inspect` says otherwise.

    `inspect` receives the file's stripped lines and returns `"already_present"`,
    `"skipped_user_rule"` or `None` (append). Symlinks and non-regular files are
    never followed or modified, read-only files are left alone, and an existing
    file's line endings are preserved.
    """
    display = ignore_path.name
    manual_hint = f"Please add '{manual_rule}' manually."

    try:
        st = os.lstat(ignore_path)
    except FileNotFoundError:
        st = None
    except OSError:
        return GitignoreResult(
            status="skipped_error",
            path=ignore_path,
            warning=f"Could not inspect {display}. {manual_hint}",
        )

    if st is not None:
        if stat.S_ISLNK(st.st_mode):
            return GitignoreResult(
                status="skipped_error",
                path=ignore_path,
                warning=f"Skipping {display} because it is a symbolic link. {manual_hint}",
            )
        if not stat.S_ISREG(st.st_mode):
            return GitignoreResult(
                status="skipped_error",
                path=ignore_path,
                warning=f"Skipping {display} because it is not a regular file. {manual_hint}",
            )
        if not _is_writable_path(ignore_path, st.st_mode):
            return GitignoreResult(
                status="skipped_readonly",
                path=ignore_path,
                warning=f"'{display}' is read-only. {manual_hint}",
            )

        try:
            content = ignore_path.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            return GitignoreResult(
                status="skipped_error",
                path=ignore_path,
                warning=f"Could not read {display}. {manual_hint}",
            )

        verdict = inspect([line.strip() for line in content.splitlines()])
        if verdict == "already_present":
            return GitignoreResult(status="already_present", path=ignore_path)
        if verdict == "skipped_user_rule":
            return GitignoreResult(
                status="skipped_user_rule", path=ignore_path, warning=user_rule_warning
            )

        newline = "\r\n" if "\r\n" in content else "\n"
        body = newline.join(addition_lines) + newline
        if not content or content.endswith(("\n", "\r")):
            addition = body
        else:
            addition = f"{newline}{body}"

        try:
            flags = os.O_WRONLY | os.O_APPEND
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            fd = os.open(ignore_path, flags)
            try:
                os.write(fd, addition.encode("utf-8"))
            finally:
                os.close(fd)
        except PermissionError:
            return GitignoreResult(
                status="skipped_readonly",
                path=ignore_path,
                warning=f"Cannot modify '{display}' (permission denied). {manual_hint}",
            )
        except OSError:
            return GitignoreResult(
                status="skipped_error",
                path=ignore_path,
                warning=f"Could not update {display}. {manual_hint}",
            )
        return GitignoreResult(status="updated", path=ignore_path)

    try:
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(ignore_path, flags, 0o644)
        try:
            os.write(fd, ("\n".join(addition_lines) + "\n").encode("utf-8"))
        finally:
            os.close(fd)
    except PermissionError:
        return GitignoreResult(
            status="skipped_readonly",
            path=ignore_path,
            warning=f"Cannot create '{display}' (permission denied). {manual_hint}",
        )
    except OSError:
        return GitignoreResult(
            status="skipped_error",
            path=ignore_path,
            warning=f"Could not create '{display}'. {manual_hint}",
        )
    return GitignoreResult(status="created", path=ignore_path)


def ensure_gitignore(project_dir: Path, entry: str = GITIGNORE_ENTRY) -> GitignoreResult:
    """Ensure the REFdeck storage folder is listed in `.gitignore` safely."""
    project_root = project_dir.resolve(strict=True)
    bare = entry.strip().strip("/")
    if not bare:
        bare = STORAGE_DIR_NAME
    canonical_entry = f"{bare}/"
    equivalents = {bare, f"{bare}/", f"/{bare}", f"/{bare}/"}

    def inspect(lines: list[str]) -> str | None:
        if any(line in equivalents for line in lines if not line.startswith("#")):
            return "already_present"
        return None

    return _ensure_lines_in_ignore_file(
        project_root / GITIGNORE_FILENAME,
        manual_rule=canonical_entry,
        inspect=inspect,
        addition_lines=[canonical_entry],
    )


def agent_ignore_rules(storage_dir_name: str = STORAGE_DIR_NAME) -> list[str]:
    """Return the `.ignore` rules that re-include the storage folder for file search.

    `.gitignore` keeps references out of Git, but ripgrep-style file search (used
    by coding-agent `@` autocomplete) honours it too. `.ignore` is read by those
    tools, takes precedence over `.gitignore`, and is never read by Git. The rules
    are anchored to the project root, cover group sub-folders and files hidden by
    broader patterns such as `*.png`, and keep in-flight temp fragments hidden.
    """
    name = validate_storage_dir_name(storage_dir_name)
    return [f"!/{name}/", f"!/{name}/**", f"/{name}/**/{TEMP_FILE_PREFIX}*"]


def agent_ignore_verdict(lines: list[str], storage_dir_name: str = STORAGE_DIR_NAME) -> str | None:
    """Classify `.ignore` lines: `"already_present"`, `"skipped_user_rule"` or `None`.

    Rules are replayed in order because the last matching rule wins. An explicit
    user rule hiding the storage folder (`refds/`, `/refds`, ...) is respected.
    """
    name = validate_storage_dir_name(storage_dir_name)
    whitelist_dir, whitelist_all, hide_temps = agent_ignore_rules(name)
    hiding = {name, f"{name}/", f"/{name}", f"/{name}/"}
    user_hides = has_dir = has_all = temps_hidden = False
    for raw in lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped in hiding:
            user_hides, has_dir, has_all = True, False, False
        elif stripped == whitelist_dir:
            user_hides, has_dir = False, True
        elif stripped == whitelist_all:
            has_all, temps_hidden = True, False
        elif stripped == hide_temps:
            temps_hidden = has_all
    if user_hides:
        return "skipped_user_rule"
    if has_dir and has_all and temps_hidden:
        return "already_present"
    return None


def ensure_agent_ignore(
    project_dir: Path, storage_dir_name: str = STORAGE_DIR_NAME
) -> GitignoreResult:
    """Ensure `.ignore` re-includes the storage folder for coding-agent file search.

    Git does not read `.ignore`, so references stay out of commits. An explicit
    user rule in `.ignore` that hides the storage folder is respected.
    """
    project_root = project_dir.resolve(strict=True)
    rules = agent_ignore_rules(storage_dir_name)
    name = validate_storage_dir_name(storage_dir_name)

    return _ensure_lines_in_ignore_file(
        project_root / AGENT_IGNORE_FILENAME,
        manual_rule="', '".join(rules),
        inspect=lambda lines: agent_ignore_verdict(lines, name),
        addition_lines=[
            f"# REFdeck: keep {name}/ visible to coding-agent file search (@ mentions).",
            f"# Git does not read this file; .gitignore still keeps {name}/ out of commits.",
            *rules,
        ],
        user_rule_warning=(
            f"{AGENT_IGNORE_FILENAME} hides '{name}/' on purpose; leaving it unchanged, "
            "so coding agents may not list your references."
        ),
    )


class StorageManager:
    """Manages REFdeck storage directory, groups, and symlink/race protections."""

    def __init__(
        self,
        project_dir: Path,
        storage_dir_name: str = STORAGE_DIR_NAME,
        *,
        read_only: bool = False,
    ) -> None:
        """Open (and by default create/verify) project storage.

        `read_only=True` is for inspection commands (list/status/doctor/clip): it
        never creates directories, writes a probe file, or sweeps temp files, and
        it works on read-only filesystems. The storage directory must exist.
        """
        try:
            validated_dir = validate_storage_dir_name(storage_dir_name)
        except ValueError as exc:
            raise StorageSecurityError(str(exc)) from exc

        self.read_only = read_only
        self.storage_dir_name = validated_dir
        self.project_dir = self._validate_project_dir(project_dir, require_writable=not read_only)
        self.storage_dir = self.project_dir / validated_dir
        self._lock = threading.Lock()
        self._active_temp_files: set[Path] = set()
        if read_only:
            self._ensure_safe_dir(
                self.storage_dir,
                self.project_dir,
                self.storage_dir_name,
                create=False,
                require_writable=False,
            )
            return
        self._init_storage_dir()
        self.cleanup_abandoned_temp_files(DEFAULT_TEMP_ABANDONED_AGE_SECONDS)

    @staticmethod
    def _validate_project_dir(project_dir: Path, *, require_writable: bool = True) -> Path:
        try:
            resolved = project_dir.resolve(strict=True)
        except FileNotFoundError as exc:
            raise StorageUnavailableError("Project directory does not exist.") from exc
        except OSError as exc:
            raise StorageUnavailableError("Project directory is not accessible.") from exc

        try:
            st = os.stat(resolved)
        except OSError as exc:
            raise StorageUnavailableError("Project directory is not accessible.") from exc

        if not stat.S_ISDIR(st.st_mode):
            raise StorageUnavailableError("Project path is not a directory.")

        if not os.access(resolved, os.R_OK | os.X_OK):
            raise StorageUnavailableError("Project directory is not accessible.")
        if require_writable and not _is_writable_path(resolved, st.st_mode):
            raise StorageUnavailableError("Project directory is not writable.")
        return resolved

    def _init_storage_dir(self) -> None:
        self._ensure_safe_dir(self.storage_dir, self.project_dir, self.storage_dir_name)
        self._verify_write_probe()

    @staticmethod
    def _ensure_safe_dir(
        target: Path,
        expected_parent: Path,
        expected_name: str,
        *,
        create: bool = True,
        require_writable: bool = True,
    ) -> None:
        """Create directory if missing and verify non-symlink containment and permissions."""
        try:
            st = os.lstat(target)
        except FileNotFoundError:
            if not create:
                raise StorageUnavailableError("Storage directory does not exist.") from None
            try:
                target.mkdir(mode=0o755, exist_ok=False)
            except FileExistsError:
                st = os.lstat(target)
            except OSError as exc:
                if exc.errno == errno.ENOSPC:
                    raise StorageFullError("Insufficient disk space to create storage directory.") from exc
                raise StorageUnavailableError("Unable to create storage directory.") from exc
            else:
                st = os.lstat(target)
        except OSError as exc:
            raise StorageUnavailableError("Unable to inspect storage directory.") from exc

        if stat.S_ISLNK(st.st_mode):
            raise StorageSecurityError("Storage directory must not be a symbolic link.")
        if not stat.S_ISDIR(st.st_mode):
            raise StorageSecurityError("Storage path exists and is not a directory.")

        resolved = target.resolve(strict=True)
        if resolved.parent != expected_parent or resolved.name != expected_name:
            raise StorageSecurityError("Storage directory escaped project root.")
        if not os.access(target, os.R_OK | os.X_OK):
            raise StorageUnavailableError("Storage directory is not accessible.")
        if require_writable and not _is_writable_path(target, st.st_mode):
            raise StorageUnavailableError("Storage directory is not writable.")

    def _verify_write_probe(self) -> None:
        probe_name = f"{TEMP_FILE_PREFIX}probe_{secrets.token_hex(8)}"
        with self._open_dir_fd() as dir_fd:
            flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            try:
                if dir_fd is not None:
                    fd = os.open(probe_name, flags, 0o600, dir_fd=dir_fd)
                    os.close(fd)
                    os.unlink(probe_name, dir_fd=dir_fd)
                else:
                    probe_path = self.storage_dir / probe_name
                    fd = os.open(probe_path, flags, 0o600)
                    os.close(fd)
                    probe_path.unlink()
            except OSError as exc:
                if exc.errno == errno.ENOSPC:
                    raise StorageFullError("Insufficient disk space in storage directory.") from exc
                raise StorageUnavailableError("Storage directory is not writable.") from exc

    def _group_path(self, group: str = "") -> Path:
        clean_group = validate_group_name(group)
        return self.storage_dir / clean_group if clean_group else self.storage_dir

    @contextmanager
    def _open_dir_fd(self, group: str = "", *, create: bool = False) -> Iterator[int | None]:
        """Open root storage or a validated group folder safely with O_NOFOLLOW."""
        clean_group = validate_group_name(group)
        target_dir = self.storage_dir / clean_group if clean_group else self.storage_dir
        if clean_group and create:
            self._ensure_safe_dir(target_dir, self.storage_dir, clean_group)

        try:
            l_st = os.lstat(target_dir)
        except OSError as exc:
            raise StorageUnavailableError("Storage directory is unavailable.") from exc

        if stat.S_ISLNK(l_st.st_mode) or not stat.S_ISDIR(l_st.st_mode):
            raise StorageSecurityError("Storage directory failed integrity check.")

        if clean_group:
            resolved = target_dir.resolve(strict=True)
            if resolved.parent != self.storage_dir or resolved.name != clean_group:
                raise StorageSecurityError("Group directory escaped storage root.")

        if not _supports_dir_fd():
            yield None
            return

        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        try:
            fd = os.open(target_dir, flags)
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                raise StorageSecurityError("Storage directory must not be a symbolic link.") from exc
            raise StorageUnavailableError("Storage directory is unavailable.") from exc

        try:
            f_st = os.fstat(fd)
            if (f_st.st_dev, f_st.st_ino) != (l_st.st_dev, l_st.st_ino):
                raise StorageSecurityError("Storage directory changed unexpectedly.")
            yield fd
        finally:
            os.close(fd)

    def create_temp_file(self) -> tuple[Path, int]:
        """Create an exclusive temporary file inside storage root and return (path, fd)."""
        with self._open_dir_fd() as dir_fd:
            for _ in range(16):
                temp_name = f"{TEMP_FILE_PREFIX}{secrets.token_hex(12)}"
                temp_path = self.storage_dir / temp_name
                flags = os.O_CREAT | os.O_EXCL | os.O_RDWR
                if hasattr(os, "O_NOFOLLOW"):
                    flags |= os.O_NOFOLLOW
                try:
                    if dir_fd is not None:
                        fd = os.open(temp_name, flags, 0o600, dir_fd=dir_fd)
                    else:
                        fd = os.open(temp_path, flags, 0o600)
                except FileExistsError:
                    continue
                except OSError as exc:
                    if exc.errno == errno.ENOSPC:
                        raise StorageFullError("Insufficient disk space for upload.") from exc
                    if exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
                        raise StorageUnavailableError("Storage directory is not writable.") from exc
                    raise StorageError("Unable to allocate temporary upload file.") from exc

                with self._lock:
                    self._active_temp_files.add(temp_path)
                return temp_path, fd
        raise StorageError("Failed to create unique temporary upload file.")

    def discard_temp_file(self, temp_path: Path) -> None:
        """Safely remove a temporary file created inside storage root."""
        with self._lock:
            self._active_temp_files.discard(temp_path)

        if temp_path.parent != self.storage_dir or not temp_path.name.startswith(TEMP_FILE_PREFIX):
            return
        try:
            with self._open_dir_fd() as dir_fd:
                if dir_fd is not None:
                    os.unlink(temp_path.name, dir_fd=dir_fd)
                else:
                    temp_path.unlink(missing_ok=True)
        except (FileNotFoundError, StorageError, OSError):
            pass

    def cleanup_temp_files(self) -> None:
        """Clean up active temporary upload files tracked by this manager."""
        with self._lock:
            paths = list(self._active_temp_files)
            self._active_temp_files.clear()
        for path in paths:
            self.discard_temp_file(path)

    def cleanup_abandoned_temp_files(
        self,
        max_age_seconds: int = DEFAULT_TEMP_ABANDONED_AGE_SECONDS,
    ) -> int:
        """Remove stale orphaned `.refdeck_tmp_*` files from prior crashed sessions."""
        removed = 0
        now = time.time()
        try:
            with self._open_dir_fd() as dir_fd:
                scan_target: int | Path = (
                    dir_fd
                    if (dir_fd is not None and os.scandir in os.supports_fd)
                    else self.storage_dir
                )
                with os.scandir(scan_target) as entries:
                    for entry in entries:
                        if not entry.name.startswith(TEMP_FILE_PREFIX):
                            continue
                        candidate = self.storage_dir / entry.name
                        with self._lock:
                            if candidate in self._active_temp_files:
                                continue
                        try:
                            if entry.is_symlink():
                                continue
                            st = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        if not stat.S_ISREG(st.st_mode):
                            continue
                        if max_age_seconds > 0 and (now - st.st_mtime) < max_age_seconds:
                            continue
                        try:
                            if dir_fd is not None:
                                os.unlink(entry.name, dir_fd=dir_fd)
                            else:
                                candidate.unlink(missing_ok=True)
                            removed += 1
                        except OSError:
                            pass
        except (StorageError, OSError):
            return removed
        return removed

    def _build_reference_record(
        self,
        *,
        name: str,
        group: str,
        size_bytes: int,
        modified_at: float,
        fmt: str = "",
    ) -> ReferenceFile:
        clean_group = validate_group_name(group)
        idx = validate_managed_filename(name)
        rel = f"{self.storage_dir_name}/{clean_group}/{name}" if clean_group else f"{self.storage_dir_name}/{name}"
        full = (self.storage_dir / clean_group / name) if clean_group else (self.storage_dir / name)
        return ReferenceFile(
            name=name,
            index=idx,
            relative_path=rel,
            path=full,
            size_bytes=size_bytes,
            modified_at=modified_at,
            group=clean_group,
            fmt=fmt or infer_format_from_filename(name),
        )

    def _scan_occupied_indices(self, group_dir: Path, dir_fd: int | None) -> set[int]:
        occupied: set[int] = set()
        scan_target: int | Path = (
            dir_fd if (dir_fd is not None and os.scandir in os.supports_fd) else group_dir
        )
        with os.scandir(scan_target) as entries:
            for entry in entries:
                match = OCCUPIED_INDEX_RE.match(entry.name)
                if match is not None:
                    occupied.add(int(match.group(1)))
        return occupied

    def _atomic_link_or_copy(
        self,
        *,
        src_path: Path,
        dst_path: Path,
        dst_name: str,
        src_dir_fd: int | None,
        dst_dir_fd: int | None,
    ) -> bool:
        """Create `dst_path` exclusively from `src_path`, returning False on EEXIST."""
        if hasattr(os, "link"):
            try:
                if (
                    src_dir_fd is not None
                    and dst_dir_fd is not None
                    and os.link in os.supports_dir_fd
                ):
                    os.link(
                        src_path.name,
                        dst_name,
                        src_dir_fd=src_dir_fd,
                        dst_dir_fd=dst_dir_fd,
                    )
                else:
                    os.link(src_path, dst_path)
                self._apply_reference_mode(dst_path, dst_name, dst_dir_fd)
                return True
            except FileExistsError:
                return False
            except OSError as exc:
                if exc.errno not in _LINK_FALLBACK_ERRNOS:
                    if exc.errno == errno.ENOSPC:
                        raise StorageFullError("Insufficient disk space while saving file.") from exc
                    if exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
                        raise StorageUnavailableError("Storage directory is not writable.") from exc
                    raise StorageError("Unable to save reference file.") from exc

        return self._copy_excl(
            src_path=src_path,
            dst_path=dst_path,
            dst_name=dst_name,
            src_dir_fd=src_dir_fd,
            dst_dir_fd=dst_dir_fd,
        )

    @staticmethod
    def _apply_reference_mode(dst_path: Path, dst_name: str, dst_dir_fd: int | None) -> None:
        """Best-effort chmod so linked files match copied ones (0o644 minus umask)."""
        try:
            if dst_dir_fd is not None and os.chmod in os.supports_dir_fd:
                os.chmod(dst_name, _REFERENCE_FILE_MODE, dir_fd=dst_dir_fd)
            else:
                os.chmod(dst_path, _REFERENCE_FILE_MODE)
        except (OSError, NotImplementedError):
            pass  # e.g. Android shared storage ignores POSIX modes.

    @staticmethod
    def _copy_excl(
        *,
        src_path: Path,
        dst_path: Path,
        dst_name: str,
        src_dir_fd: int | None,
        dst_dir_fd: int | None,
    ) -> bool:
        dst_flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        src_flags = os.O_RDONLY
        if hasattr(os, "O_NOFOLLOW"):
            dst_flags |= os.O_NOFOLLOW
            src_flags |= os.O_NOFOLLOW

        try:
            if dst_dir_fd is not None:
                dst_fd = os.open(dst_name, dst_flags, 0o644, dir_fd=dst_dir_fd)
            else:
                dst_fd = os.open(dst_path, dst_flags, 0o644)
        except FileExistsError:
            return False
        except OSError as exc:
            if exc.errno == errno.ENOSPC:
                raise StorageFullError("Insufficient disk space while saving file.") from exc
            if exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
                raise StorageUnavailableError("Storage directory is not writable.") from exc
            raise StorageError("Unable to create target reference file.") from exc

        try:
            if src_dir_fd is not None:
                src_fd = os.open(src_path.name, src_flags, dir_fd=src_dir_fd)
            else:
                src_fd = os.open(src_path, src_flags)

            with os.fdopen(src_fd, "rb") as src_f, os.fdopen(dst_fd, "wb") as dst_f:
                shutil.copyfileobj(src_f, dst_f, length=UPLOAD_READ_CHUNK_SIZE)
                dst_f.flush()
                os.fsync(dst_f.fileno())
            return True
        except OSError as exc:
            try:
                if dst_dir_fd is not None:
                    os.unlink(dst_name, dir_fd=dst_dir_fd)
                else:
                    dst_path.unlink(missing_ok=True)
            except OSError:
                pass
            if exc.errno == errno.ENOSPC:
                raise StorageFullError("Insufficient disk space while saving file.") from exc
            if exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
                raise StorageUnavailableError("Storage directory is not writable.") from exc
            raise StorageError("Failed while writing reference file.") from exc

    def commit_temp_file(
        self,
        temp_path: Path,
        extension: str,
        preferred_stem: str | None = None,
        *,
        group: str = "",
        fmt: str = "",
    ) -> ReferenceFile:
        """Atomically promote a validated temp file into root or group storage."""
        if not extension.startswith(".") or "/" in extension or "\\" in extension:
            raise StorageSecurityError("Invalid target file extension.")
        if temp_path.parent != self.storage_dir or not temp_path.name.startswith(TEMP_FILE_PREFIX):
            raise StorageSecurityError("Temporary file must reside in REFdeck storage.")

        clean_group = validate_group_name(group)
        target_group_dir = self._group_path(clean_group)

        with self._lock:
            with self._open_dir_fd() as root_fd, self._open_dir_fd(clean_group, create=True) as group_fd:
                try:
                    t_st = (
                        os.stat(temp_path.name, dir_fd=root_fd, follow_symlinks=False)
                        if root_fd is not None
                        else os.lstat(temp_path)
                    )
                except FileNotFoundError as exc:
                    raise StorageError("Temporary upload file missing before commit.") from exc
                except OSError as exc:
                    raise StorageError("Failed to inspect temporary upload file.") from exc

                if stat.S_ISLNK(t_st.st_mode) or not stat.S_ISREG(t_st.st_mode):
                    raise StorageSecurityError("Temporary upload file failed integrity check.")

                chosen_filename: str | None = None

                if preferred_stem is not None:
                    suffix_num = 1
                    while True:
                        if suffix_num == 1:
                            candidate = f"{preferred_stem[:100]}{extension}"
                        else:
                            suffix = f"_{suffix_num}"
                            max_base = max(1, 100 - len(suffix))
                            candidate = f"{preferred_stem[:max_base]}{suffix}{extension}"
                        try:
                            validate_managed_filename(candidate)
                        except InvalidReferenceNameError:
                            break
                        if self._atomic_link_or_copy(
                            src_path=temp_path,
                            dst_path=target_group_dir / candidate,
                            dst_name=candidate,
                            src_dir_fd=root_fd,
                            dst_dir_fd=group_fd,
                        ):
                            chosen_filename = candidate
                            break
                        suffix_num += 1

                if chosen_filename is None:
                    occupied = self._scan_occupied_indices(target_group_dir, group_fd)
                    candidate_index = 1
                    while True:
                        while candidate_index in occupied:
                            candidate_index += 1
                        candidate = f"ref{candidate_index}{extension}"
                        validate_reference_filename(candidate)
                        if self._atomic_link_or_copy(
                            src_path=temp_path,
                            dst_path=target_group_dir / candidate,
                            dst_name=candidate,
                            src_dir_fd=root_fd,
                            dst_dir_fd=group_fd,
                        ):
                            chosen_filename = candidate
                            break
                        occupied.add(candidate_index)
                        candidate_index += 1

                self._active_temp_files.discard(temp_path)
                try:
                    if root_fd is not None:
                        os.unlink(temp_path.name, dir_fd=root_fd)
                    else:
                        temp_path.unlink(missing_ok=True)
                except OSError:
                    pass

                target_path = target_group_dir / chosen_filename
                try:
                    final_st = (
                        os.stat(chosen_filename, dir_fd=group_fd, follow_symlinks=False)
                        if group_fd is not None
                        else os.lstat(target_path)
                    )
                except OSError as exc:
                    raise StorageError("Saved reference file could not be verified.") from exc

                return self._build_reference_record(
                    name=chosen_filename,
                    group=clean_group,
                    size_bytes=final_st.st_size,
                    modified_at=final_st.st_mtime,
                    fmt=fmt,
                )

    def list_groups(self) -> list[str]:
        """List validated non-symlink logical group subdirectories inside storage."""
        groups: list[str] = []
        with self._open_dir_fd() as root_fd:
            scan_target: int | Path = (
                root_fd
                if (root_fd is not None and os.scandir in os.supports_fd)
                else self.storage_dir
            )
            try:
                with os.scandir(scan_target) as entries:
                    for entry in entries:
                        try:
                            if entry.is_symlink():
                                continue
                            if not entry.is_dir(follow_symlinks=False):
                                continue
                            clean = validate_group_name(entry.name)
                            if clean and clean == entry.name:
                                groups.append(clean)
                        except (InvalidReferenceNameError, OSError):
                            continue
            except OSError as exc:
                raise StorageUnavailableError("Unable to list storage groups.") from exc
        groups.sort(key=str.lower)
        return groups

    def _scan_group_references(self, group: str) -> list[ReferenceFile]:
        refs: list[ReferenceFile] = []
        group_dir = self._group_path(group)
        if group and not group_dir.exists():
            return refs
        with self._open_dir_fd(group) as dir_fd:
            scan_target: int | Path = (
                dir_fd
                if (dir_fd is not None and os.scandir in os.supports_fd)
                else group_dir
            )
            try:
                with os.scandir(scan_target) as entries:
                    for entry in entries:
                        try:
                            validate_managed_filename(entry.name)
                        except InvalidReferenceNameError:
                            continue
                        try:
                            if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                                continue
                            st = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        if not stat.S_ISREG(st.st_mode):
                            continue
                        refs.append(
                            self._build_reference_record(
                                name=entry.name,
                                group=group,
                                size_bytes=st.st_size,
                                modified_at=st.st_mtime,
                            )
                        )
            except OSError as exc:
                raise StorageUnavailableError("Unable to list storage directory.") from exc
        return refs

    def list_references(
        self,
        group: str | None = None,
        *,
        query: str = "",
        sort_by: Literal["default", "newest", "oldest", "name"] = "default",
    ) -> list[ReferenceFile]:
        """List validated REFdeck-managed regular files with optional group, search, and sort."""
        refs: list[ReferenceFile] = []
        if group is not None:
            clean_group = validate_group_name(group)
            refs.extend(self._scan_group_references(clean_group))
        else:
            refs.extend(self._scan_group_references(""))
            for grp in self.list_groups():
                refs.extend(self._scan_group_references(grp))

        needle = query.strip().lower()
        if needle:
            refs = [
                r
                for r in refs
                if needle in r.name.lower() or needle in r.ref_key.lower() or needle in r.fmt.lower()
            ]

        if sort_by == "newest":
            refs.sort(key=lambda item: (-item.modified_at, item.name.lower()))
        elif sort_by == "oldest":
            refs.sort(key=lambda item: (item.modified_at, item.name.lower()))
        elif sort_by == "name":
            refs.sort(key=lambda item: (item.name.lower(), item.group.lower()))
        else:
            refs.sort(
                key=lambda item: (
                    0 if item.group == "" else 1,
                    item.group.lower(),
                    0 if item.index is not None else 1,
                    item.index if item.index is not None else 0,
                    item.name.lower(),
                )
            )
        return refs

    def find_duplicate_by_sha256(
        self, digest_hex: str, size_bytes: int | None = None
    ) -> ReferenceFile | None:
        """Return an existing stored reference with identical SHA-256 digest, if any.

        When `size_bytes` is given, only same-size files are hashed, so a check
        no longer re-hashes the whole storage directory on every upload.
        """
        for ref in self.list_references():
            if size_bytes is not None and ref.size_bytes != size_bytes:
                continue
            try:
                if compute_file_sha256(ref.path) == digest_hex:
                    return ref
            except OSError:
                continue
        return None

    def open_reference_for_read(self, ref_key: str) -> tuple[ReferenceFile, int]:
        """Safely open a managed reference file with O_NOFOLLOW for authenticated preview."""
        group, filename = split_ref_key(ref_key)
        group_dir = self._group_path(group)
        target_path = group_dir / filename
        if group and not group_dir.is_dir():
            raise ReferenceNotFoundError("Reference file not found.")

        with self._open_dir_fd(group) as dir_fd:
            flags = os.O_RDONLY
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            try:
                fd = (
                    os.open(filename, flags, dir_fd=dir_fd)
                    if dir_fd is not None
                    else os.open(target_path, flags)
                )
            except FileNotFoundError as exc:
                raise ReferenceNotFoundError("Reference file not found.") from exc
            except OSError as exc:
                if getattr(errno, "ELOOP", None) == exc.errno:
                    raise StorageSecurityError("Refusing to read symbolic link.") from exc
                raise StorageUnavailableError("Unable to open reference file.") from exc

            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    raise StorageSecurityError("Target is not a regular file.")
                ref = self._build_reference_record(
                    name=filename,
                    group=group,
                    size_bytes=st.st_size,
                    modified_at=st.st_mtime,
                )
                return ref, fd
            except Exception:
                os.close(fd)
                raise

    def delete_reference(self, ref_key: str) -> ReferenceFile:
        """Delete a single REFdeck-managed regular file safely."""
        group, filename = split_ref_key(ref_key)
        target_dir = self._group_path(group)
        target_path = target_dir / filename
        if group and not target_dir.is_dir():
            raise ReferenceNotFoundError("Reference file not found.")

        with self._lock:
            with self._open_dir_fd(group) as dir_fd:
                try:
                    st = (
                        os.stat(filename, dir_fd=dir_fd, follow_symlinks=False)
                        if dir_fd is not None
                        else os.lstat(target_path)
                    )
                except FileNotFoundError as exc:
                    raise ReferenceNotFoundError("Reference file not found.") from exc
                except OSError as exc:
                    raise StorageUnavailableError("Unable to access reference file.") from exc

                if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                    raise InvalidReferenceNameError("Refusing to delete non-regular file.")

                try:
                    if dir_fd is not None:
                        os.unlink(filename, dir_fd=dir_fd)
                    else:
                        target_path.unlink()
                except FileNotFoundError as exc:
                    raise ReferenceNotFoundError("Reference file not found.") from exc
                except PermissionError as exc:
                    raise StorageUnavailableError("Permission denied deleting reference file.") from exc
                except OSError as exc:
                    raise StorageError("Unable to delete reference file.") from exc

                return self._build_reference_record(
                    name=filename,
                    group=group,
                    size_bytes=st.st_size,
                    modified_at=st.st_mtime,
                )

    def _relocate_file(
        self,
        *,
        src_group: str,
        src_name: str,
        dst_group: str,
        dst_name: str,
    ) -> ReferenceFile:
        """Shared non-overwriting atomic rename/move helper for managed files."""
        src_dir = self._group_path(src_group)
        dst_dir = self._group_path(dst_group)
        if src_group and not src_dir.is_dir():
            raise ReferenceNotFoundError("Reference file not found.")

        src_path = src_dir / src_name
        dst_path = dst_dir / dst_name
        same_group = src_group == dst_group

        with self._lock:
            with (
                self._open_dir_fd(src_group) as src_fd,
                self._open_dir_fd(dst_group, create=True) as dst_fd,
            ):
                try:
                    src_st = (
                        os.stat(src_name, dir_fd=src_fd, follow_symlinks=False)
                        if src_fd is not None
                        else os.lstat(src_path)
                    )
                except FileNotFoundError as exc:
                    raise ReferenceNotFoundError("Reference file not found.") from exc
                except OSError as exc:
                    raise StorageUnavailableError("Unable to access reference file.") from exc

                if stat.S_ISLNK(src_st.st_mode) or not stat.S_ISREG(src_st.st_mode):
                    raise StorageSecurityError("Refusing to modify symbolic link or non-regular file.")

                if same_group and dst_name == src_name:
                    return self._build_reference_record(
                        name=dst_name,
                        group=dst_group,
                        size_bytes=src_st.st_size,
                        modified_at=src_st.st_mtime,
                    )

                scan_target: int | Path = (
                    dst_fd
                    if (dst_fd is not None and os.scandir in os.supports_fd)
                    else dst_dir
                )
                try:
                    with os.scandir(scan_target) as entries:
                        for entry in entries:
                            if same_group and entry.name == src_name:
                                continue
                            if entry.name == dst_name or entry.name.lower() == dst_name.lower():
                                raise ReferenceConflictError(
                                    f"A file named '{entry.name}' already exists."
                                )
                except OSError as exc:
                    raise StorageUnavailableError("Unable to inspect destination directory.") from exc

                case_only_change = same_group and dst_name.lower() == src_name.lower()
                if not case_only_change:
                    linked = False
                    if hasattr(os, "link"):
                        try:
                            if (
                                src_fd is not None
                                and dst_fd is not None
                                and os.link in os.supports_dir_fd
                            ):
                                os.link(src_name, dst_name, src_dir_fd=src_fd, dst_dir_fd=dst_fd)
                            else:
                                os.link(src_path, dst_path)
                            linked = True
                        except FileExistsError as exc:
                            raise ReferenceConflictError(
                                f"A file named '{dst_name}' already exists."
                            ) from exc
                        except OSError as exc:
                            if exc.errno not in _LINK_FALLBACK_ERRNOS:
                                if exc.errno == errno.ENOSPC:
                                    raise StorageFullError("Insufficient disk space.") from exc
                                if exc.errno in (errno.EACCES, errno.EROFS):
                                    raise StorageUnavailableError("Storage directory is not writable.") from exc
                                raise StorageError("Unable to relocate reference file.") from exc

                    if linked:
                        try:
                            if src_fd is not None:
                                os.unlink(src_name, dir_fd=src_fd)
                            else:
                                src_path.unlink()
                        except OSError as exc:
                            try:
                                if dst_fd is not None:
                                    os.unlink(dst_name, dir_fd=dst_fd)
                                else:
                                    dst_path.unlink(missing_ok=True)
                            except OSError:
                                pass
                            raise StorageError("Unable to complete file relocation.") from exc
                        final_done = True
                    else:
                        final_done = False
                else:
                    final_done = False

                if not final_done:
                    try:
                        if (
                            src_fd is not None
                            and dst_fd is not None
                            and os.rename in os.supports_dir_fd
                        ):
                            os.rename(src_name, dst_name, src_dir_fd=src_fd, dst_dir_fd=dst_fd)
                        else:
                            os.rename(src_path, dst_path)
                    except FileExistsError as exc:
                        raise ReferenceConflictError(
                            f"A file named '{dst_name}' already exists."
                        ) from exc
                    except OSError as exc:
                        if exc.errno == errno.ENOSPC:
                            raise StorageFullError("Insufficient disk space.") from exc
                        if exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
                            raise StorageUnavailableError("Storage directory is not writable.") from exc
                        raise StorageError("Unable to relocate reference file.") from exc

                try:
                    final_st = (
                        os.stat(dst_name, dir_fd=dst_fd, follow_symlinks=False)
                        if dst_fd is not None
                        else os.lstat(dst_path)
                    )
                except OSError as exc:
                    raise StorageError("Relocated file could not be verified.") from exc

                if stat.S_ISLNK(final_st.st_mode) or not stat.S_ISREG(final_st.st_mode):
                    raise StorageSecurityError("Relocated target failed file integrity check.")

                return self._build_reference_record(
                    name=dst_name,
                    group=dst_group,
                    size_bytes=final_st.st_size,
                    modified_at=final_st.st_mtime,
                )

    def rename_reference(self, old_key: str, new_name: str) -> ReferenceFile:
        """Safely rename a REFdeck-managed file inside its directory while keeping extension."""
        group, old_name = split_ref_key(old_key)
        target_name = resolve_rename_target(old_name, new_name)
        return self._relocate_file(
            src_group=group,
            src_name=old_name,
            dst_group=group,
            dst_name=target_name,
        )

    def move_reference(self, ref_key: str, target_group: str) -> ReferenceFile:
        """Safely move a reference between logical groups without renaming other files."""
        src_group, filename = split_ref_key(ref_key)
        dst_group = validate_group_name(target_group)
        return self._relocate_file(
            src_group=src_group,
            src_name=filename,
            dst_group=dst_group,
            dst_name=filename,
        )
