"""Safe file storage, sequential naming, and .gitignore management for REFdeck."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import errno
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import threading
from typing import Iterator, Literal

from refdeck.config import (
    GITIGNORE_ENTRY,
    GITIGNORE_FILENAME,
    MANAGED_FILENAME_RE,
    OCCUPIED_INDEX_RE,
    REFERENCE_FILENAME_RE,
    STORAGE_DIR_NAME,
    TEMP_FILE_PREFIX,
    UPLOAD_READ_CHUNK_SIZE,
)

_WINDOWS_RESERVED_STEMS = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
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
    }
)
_ALLOWED_RENAME_STEM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _-]{0,99}$")

_GITIGNORE_EQUIVALENTS = frozenset({"refds", "refds/", "/refds", "/refds/"})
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
    """Raised when renaming would collide with an existing reference file."""


class InvalidReferenceNameError(StorageSecurityError):
    """Raised when a reference filename fails strict validation."""


@dataclass(frozen=True)
class ReferenceFile:
    """Metadata describing a single stored reference image."""

    name: str
    index: int | None
    relative_path: str
    path: Path
    size_bytes: int
    modified_at: float


@dataclass(frozen=True)
class GitignoreResult:
    """Outcome of ensuring refds/ is present in .gitignore."""

    status: Literal[
        "created",
        "updated",
        "already_present",
        "skipped_readonly",
        "skipped_error",
    ]
    path: Path
    warning: str | None = None


def _is_posix_readonly_mode(mode: int) -> bool:
    """Check if mode lacks all write bits (relevant even when euid == 0)."""
    return (stat.S_IMODE(mode) & 0o222) == 0


def _is_writable_path(path: Path, st_mode: int) -> bool:
    """Check writability via os.access plus POSIX mode bits for root."""
    if not os.access(path, os.W_OK):
        return False
    if hasattr(os, "geteuid") and os.geteuid() == 0 and _is_posix_readonly_mode(st_mode):
        return False
    return True


def _supports_dir_fd() -> bool:
    """Return True when dir_fd operations and O_NOFOLLOW are supported."""
    return (
        os.name == "posix"
        and hasattr(os, "O_DIRECTORY")
        and hasattr(os, "O_NOFOLLOW")
        and os.open in os.supports_dir_fd
        and os.unlink in os.supports_dir_fd
        and os.stat in os.supports_dir_fd
    )


def validate_reference_filename(filename: str) -> int:
    """Validate a strict sequential `refN.ext` filename and return its index."""
    if not filename or "\x00" in filename or "/" in filename or "\\" in filename:
        raise InvalidReferenceNameError("Invalid reference filename.")
    match = REFERENCE_FILENAME_RE.fullmatch(filename)
    if match is None:
        raise InvalidReferenceNameError("Invalid reference filename.")
    return int(match.group(1))


def validate_managed_filename(filename: str) -> int | None:
    """Validate any REFdeck-managed image filename and return sequential index if `refN.ext`."""
    if not filename or "\x00" in filename or "/" in filename or "\\" in filename:
        raise InvalidReferenceNameError("Invalid reference filename.")
    if MANAGED_FILENAME_RE.fullmatch(filename) is None:
        raise InvalidReferenceNameError("Invalid reference filename.")
    stem = filename.rsplit(".", 1)[0]
    if re.fullmatch(r"ref0[0-9]*", stem):
        raise InvalidReferenceNameError("Invalid reference filename.")
    ref_match = REFERENCE_FILENAME_RE.fullmatch(filename)
    return int(ref_match.group(1)) if ref_match is not None else None


def resolve_rename_target(old_name: str, new_name: str) -> str:
    """Validate and sanitize a new filename while strictly preserving original extension."""
    validate_managed_filename(old_name)
    if not isinstance(new_name, str):
        raise InvalidReferenceNameError("Target filename must be text.")

    raw = new_name.strip()
    if not raw or len(raw) > 120:
        raise InvalidReferenceNameError("Target filename must be between 1 and 120 characters.")

    if "\x00" in raw or "/" in raw or "\\" in raw or ".." in raw or raw.startswith("."):
        raise InvalidReferenceNameError("Target filename contains forbidden path characters.")

    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise InvalidReferenceNameError("Target filename contains invalid control characters.")

    orig_ext = "." + old_name.rsplit(".", 1)[1].lower()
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
    if cleaned_stem.lower() in _WINDOWS_RESERVED_STEMS:
        raise InvalidReferenceNameError("Filename uses a reserved system name.")

    target_name = f"{cleaned_stem}{orig_ext}"
    validate_managed_filename(target_name)
    return target_name


def ensure_gitignore(project_dir: Path) -> GitignoreResult:
    """Ensure `refds/` is listed in the project's `.gitignore` without clobbering rules."""
    project_root = project_dir.resolve(strict=True)
    gitignore_path = project_root / GITIGNORE_FILENAME

    try:
        st = os.lstat(gitignore_path)
    except FileNotFoundError:
        st = None
    except OSError:
        return GitignoreResult(
            status="skipped_error",
            path=gitignore_path,
            warning=(
                f"Could not inspect {GITIGNORE_FILENAME}. "
                f"Please add '{GITIGNORE_ENTRY}' to {GITIGNORE_FILENAME} manually."
            ),
        )

    if st is not None:
        if stat.S_ISLNK(st.st_mode):
            return GitignoreResult(
                status="skipped_error",
                path=gitignore_path,
                warning=(
                    f"Skipping {GITIGNORE_FILENAME} because it is a symbolic link. "
                    f"Please add '{GITIGNORE_ENTRY}' manually."
                ),
            )
        if not stat.S_ISREG(st.st_mode):
            return GitignoreResult(
                status="skipped_error",
                path=gitignore_path,
                warning=(
                    f"Skipping {GITIGNORE_FILENAME} because it is not a regular file. "
                    f"Please add '{GITIGNORE_ENTRY}' manually."
                ),
            )
        if not _is_writable_path(gitignore_path, st.st_mode):
            return GitignoreResult(
                status="skipped_readonly",
                path=gitignore_path,
                warning=(
                    f"'{GITIGNORE_FILENAME}' is read-only. "
                    f"Please add '{GITIGNORE_ENTRY}' manually."
                ),
            )

        try:
            content = gitignore_path.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            return GitignoreResult(
                status="skipped_error",
                path=gitignore_path,
                warning=(
                    f"Could not read {GITIGNORE_FILENAME}. "
                    f"Please add '{GITIGNORE_ENTRY}' manually."
                ),
            )

        for raw_line in content.splitlines():
            stripped = raw_line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if stripped in _GITIGNORE_EQUIVALENTS:
                return GitignoreResult(status="already_present", path=gitignore_path)

        newline = "\r\n" if "\r\n" in content else "\n"
        if not content:
            addition = f"{GITIGNORE_ENTRY}{newline}"
        elif content.endswith(("\n", "\r")):
            addition = f"{GITIGNORE_ENTRY}{newline}"
        else:
            addition = f"{newline}{GITIGNORE_ENTRY}{newline}"

        try:
            flags = os.O_WRONLY | os.O_APPEND
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            fd = os.open(gitignore_path, flags)
            try:
                os.write(fd, addition.encode("utf-8"))
            finally:
                os.close(fd)
        except PermissionError:
            return GitignoreResult(
                status="skipped_readonly",
                path=gitignore_path,
                warning=(
                    f"'{GITIGNORE_FILENAME}' is read-only. "
                    f"Please add '{GITIGNORE_ENTRY}' manually."
                ),
            )
        except OSError:
            return GitignoreResult(
                status="skipped_error",
                path=gitignore_path,
                warning=(
                    f"Could not update {GITIGNORE_FILENAME}. "
                    f"Please add '{GITIGNORE_ENTRY}' manually."
                ),
            )
        return GitignoreResult(status="updated", path=gitignore_path)

    # Use O_EXCL + O_NOFOLLOW so missing .gitignore cannot follow a symlink race.
    try:
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(gitignore_path, flags, 0o644)
        try:
            os.write(fd, f"{GITIGNORE_ENTRY}\n".encode("utf-8"))
        finally:
            os.close(fd)
    except PermissionError:
        return GitignoreResult(
            status="skipped_readonly",
            path=gitignore_path,
            warning=(
                f"Cannot create '{GITIGNORE_FILENAME}' (permission denied). "
                f"Please add '{GITIGNORE_ENTRY}' manually."
            ),
        )
    except OSError:
        return GitignoreResult(
            status="skipped_error",
            path=gitignore_path,
            warning=(
                f"Could not create '{GITIGNORE_FILENAME}'. "
                f"Please add '{GITIGNORE_ENTRY}' manually."
            ),
        )
    return GitignoreResult(status="created", path=gitignore_path)


class StorageManager:
    """Manages REFdeck's `refds/` directory with symlink and race protections."""

    def __init__(
        self,
        project_dir: Path,
        storage_dir_name: str = STORAGE_DIR_NAME,
    ) -> None:
        """Validate project directory and initialize the `refds/` storage folder."""
        if not storage_dir_name or "/" in storage_dir_name or "\\" in storage_dir_name:
            raise StorageSecurityError("Invalid storage directory name.")
        if storage_dir_name in (".", ".."):
            raise StorageSecurityError("Invalid storage directory name.")

        self.storage_dir_name = storage_dir_name
        self.project_dir = self._validate_project_dir(project_dir)
        self.storage_dir = self.project_dir / storage_dir_name
        self._lock = threading.Lock()
        self._active_temp_files: set[Path] = set()
        self._init_storage_dir()

    @staticmethod
    def _validate_project_dir(project_dir: Path) -> Path:
        """Ensure project_dir exists, is a directory, and is writable."""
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
        if not _is_writable_path(resolved, st.st_mode):
            raise StorageUnavailableError("Project directory is not writable.")
        return resolved

    def _init_storage_dir(self) -> None:
        """Create `refds/` safely, rejecting symlinks or non-directory targets."""
        try:
            st = os.lstat(self.storage_dir)
        except FileNotFoundError:
            try:
                self.storage_dir.mkdir(mode=0o755, exist_ok=False)
            except FileExistsError:
                st = os.lstat(self.storage_dir)
            except OSError as exc:
                if exc.errno == errno.ENOSPC:
                    raise StorageFullError("Insufficient disk space to create storage directory.") from exc
                raise StorageUnavailableError("Unable to create storage directory.") from exc
            else:
                st = os.lstat(self.storage_dir)
        except OSError as exc:
            raise StorageUnavailableError("Unable to inspect storage directory.") from exc

        if stat.S_ISLNK(st.st_mode):
            raise StorageSecurityError("Storage directory must not be a symbolic link.")
        if not stat.S_ISDIR(st.st_mode):
            raise StorageSecurityError("Storage path exists and is not a directory.")

        resolved_storage = self.storage_dir.resolve(strict=True)
        if resolved_storage.parent != self.project_dir or resolved_storage.name != self.storage_dir_name:
            raise StorageSecurityError("Storage directory escaped project root.")

        if not os.access(self.storage_dir, os.R_OK | os.X_OK):
            raise StorageUnavailableError("Storage directory is not accessible.")
        if not _is_writable_path(self.storage_dir, st.st_mode):
            raise StorageUnavailableError("Storage directory is not writable.")

        self._verify_write_probe()

    def _verify_write_probe(self) -> None:
        """Verify actual filesystem write capability (e.g. catches read-only mounts)."""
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

    @contextmanager
    def _open_dir_fd(self) -> Iterator[int | None]:
        """Open `refds/` with O_DIRECTORY | O_NOFOLLOW to defeat symlink/TOCTOU races."""
        try:
            l_st = os.lstat(self.storage_dir)
        except OSError as exc:
            raise StorageUnavailableError("Storage directory is unavailable.") from exc

        if stat.S_ISLNK(l_st.st_mode) or not stat.S_ISDIR(l_st.st_mode):
            raise StorageSecurityError("Storage directory failed integrity check.")

        if not _supports_dir_fd():
            yield None
            return

        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        try:
            fd = os.open(self.storage_dir, flags)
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
        """Create an exclusive temporary file inside `refds/` and return (path, fd)."""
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
        """Safely remove a temporary file created inside `refds/`."""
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
        except (FileNotFoundError, StorageError):
            pass
        except OSError:
            pass

    def cleanup_temp_files(self) -> None:
        """Clean up any active temporary upload files tracked by this manager."""
        with self._lock:
            paths = list(self._active_temp_files)
            self._active_temp_files.clear()
        for path in paths:
            self.discard_temp_file(path)

    def _scan_occupied_indices(self, dir_fd: int | None) -> set[int]:
        """Collect all integer indices currently occupied by `refN.*` entries."""
        occupied: set[int] = set()
        scan_target: int | Path = dir_fd if (dir_fd is not None and os.scandir in os.supports_fd) else self.storage_dir
        with os.scandir(scan_target) as entries:
            for entry in entries:
                match = OCCUPIED_INDEX_RE.match(entry.name)
                if match is not None:
                    occupied.add(int(match.group(1)))
        return occupied

    def _try_commit_filename(
        self,
        temp_path: Path,
        filename: str,
        dir_fd: int | None,
    ) -> bool:
        """Atomically link or exclusively copy temp_path to filename; return False on EEXIST."""
        target_path = self.storage_dir / filename
        if hasattr(os, "link"):
            try:
                if dir_fd is not None and os.link in os.supports_dir_fd:
                    os.link(
                        temp_path.name,
                        filename,
                        src_dir_fd=dir_fd,
                        dst_dir_fd=dir_fd,
                    )
                else:
                    os.link(temp_path, target_path)
                return True
            except FileExistsError:
                return False
            except OSError as exc:
                if exc.errno not in _LINK_FALLBACK_ERRNOS:
                    if exc.errno == errno.ENOSPC:
                        raise StorageFullError("Insufficient disk space while saving file.") from exc
                    if exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
                        raise StorageUnavailableError("Storage directory is not writable.") from exc
                    raise StorageError("Unable to save uploaded reference file.") from exc

        return self._commit_via_excl_copy(
            temp_path=temp_path,
            filename=filename,
            dir_fd=dir_fd,
        )

    def commit_temp_file(
        self,
        temp_path: Path,
        extension: str,
        preferred_stem: str | None = None,
    ) -> ReferenceFile:
        """Atomically promote a validated temp file to `refN.ext` or `preferred_stem.ext`."""
        if not extension.startswith(".") or "/" in extension or "\\" in extension:
            raise StorageSecurityError("Invalid target file extension.")
        if temp_path.parent != self.storage_dir or not temp_path.name.startswith(TEMP_FILE_PREFIX):
            raise StorageSecurityError("Temporary file must reside in REFdeck storage.")

        with self._lock:
            with self._open_dir_fd() as dir_fd:
                try:
                    t_st = (
                        os.stat(temp_path.name, dir_fd=dir_fd, follow_symlinks=False)
                        if dir_fd is not None
                        else os.lstat(temp_path)
                    )
                except FileNotFoundError as exc:
                    raise StorageError("Temporary upload file missing before commit.") from exc
                except OSError as exc:
                    raise StorageError("Failed to inspect temporary upload file.") from exc

                if stat.S_ISLNK(t_st.st_mode) or not stat.S_ISREG(t_st.st_mode):
                    raise StorageSecurityError("Temporary upload file failed integrity check.")

                chosen_filename: str | None = None
                chosen_index: int | None = None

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
                            candidate_index = validate_managed_filename(candidate)
                        except InvalidReferenceNameError:
                            # Fallback to sequential naming if candidate cannot satisfy rules.
                            break
                        if self._try_commit_filename(temp_path, candidate, dir_fd):
                            chosen_filename = candidate
                            chosen_index = candidate_index
                            break
                        suffix_num += 1

                if chosen_filename is None:
                    occupied = self._scan_occupied_indices(dir_fd)
                    candidate_index = 1
                    while True:
                        while candidate_index in occupied:
                            candidate_index += 1
                        candidate = f"ref{candidate_index}{extension}"
                        validate_reference_filename(candidate)
                        if self._try_commit_filename(temp_path, candidate, dir_fd):
                            chosen_filename = candidate
                            chosen_index = candidate_index
                            break
                        occupied.add(candidate_index)
                        candidate_index += 1

                self._active_temp_files.discard(temp_path)
                try:
                    if dir_fd is not None:
                        os.unlink(temp_path.name, dir_fd=dir_fd)
                    else:
                        temp_path.unlink(missing_ok=True)
                except OSError:
                    pass

                target_path = self.storage_dir / chosen_filename
                try:
                    final_st = (
                        os.stat(chosen_filename, dir_fd=dir_fd, follow_symlinks=False)
                        if dir_fd is not None
                        else os.lstat(target_path)
                    )
                except OSError as exc:
                    raise StorageError("Saved reference file could not be verified.") from exc

                return ReferenceFile(
                    name=chosen_filename,
                    index=chosen_index,
                    relative_path=f"{self.storage_dir_name}/{chosen_filename}",
                    path=target_path,
                    size_bytes=final_st.st_size,
                    modified_at=final_st.st_mtime,
                )

    def _commit_via_excl_copy(
        self,
        temp_path: Path,
        filename: str,
        dir_fd: int | None,
    ) -> bool:
        """Fallback exclusive creation + stream copy for filesystems lacking hard links."""
        dst_flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        src_flags = os.O_RDONLY
        if hasattr(os, "O_NOFOLLOW"):
            dst_flags |= os.O_NOFOLLOW
            src_flags |= os.O_NOFOLLOW

        target_path = self.storage_dir / filename
        try:
            if dir_fd is not None:
                dst_fd = os.open(filename, dst_flags, 0o644, dir_fd=dir_fd)
            else:
                dst_fd = os.open(target_path, dst_flags, 0o644)
        except FileExistsError:
            return False
        except OSError as exc:
            if exc.errno == errno.ENOSPC:
                raise StorageFullError("Insufficient disk space while saving file.") from exc
            if exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
                raise StorageUnavailableError("Storage directory is not writable.") from exc
            raise StorageError("Unable to create target reference file.") from exc

        try:
            if dir_fd is not None:
                src_fd = os.open(temp_path.name, src_flags, dir_fd=dir_fd)
            else:
                src_fd = os.open(temp_path, src_flags)

            with os.fdopen(src_fd, "rb") as src_f, os.fdopen(dst_fd, "wb") as dst_f:
                shutil.copyfileobj(src_f, dst_f, length=UPLOAD_READ_CHUNK_SIZE)
                dst_f.flush()
                os.fsync(dst_f.fileno())
            return True
        except OSError as exc:
            try:
                if dir_fd is not None:
                    os.unlink(filename, dir_fd=dir_fd)
                else:
                    target_path.unlink(missing_ok=True)
            except OSError:
                pass
            if exc.errno == errno.ENOSPC:
                raise StorageFullError("Insufficient disk space while saving file.") from exc
            if exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
                raise StorageUnavailableError("Storage directory is not writable.") from exc
            raise StorageError("Failed while writing uploaded reference file.") from exc

    def list_references(self) -> list[ReferenceFile]:
        """List validated REFdeck-managed regular files sorted cleanly."""
        refs: list[ReferenceFile] = []
        with self._open_dir_fd() as dir_fd:
            scan_target: int | Path = dir_fd if (dir_fd is not None and os.scandir in os.supports_fd) else self.storage_dir
            try:
                with os.scandir(scan_target) as entries:
                    for entry in entries:
                        try:
                            idx = validate_managed_filename(entry.name)
                        except InvalidReferenceNameError:
                            continue
                        try:
                            if entry.is_symlink():
                                continue
                            if not entry.is_file(follow_symlinks=False):
                                continue
                            st = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        if not stat.S_ISREG(st.st_mode):
                            continue
                        refs.append(
                            ReferenceFile(
                                name=entry.name,
                                index=idx,
                                relative_path=f"{self.storage_dir_name}/{entry.name}",
                                path=self.storage_dir / entry.name,
                                size_bytes=st.st_size,
                                modified_at=st.st_mtime,
                            )
                        )
            except OSError as exc:
                raise StorageUnavailableError("Unable to list storage directory.") from exc

        refs.sort(
            key=lambda item: (
                0 if item.index is not None else 1,
                item.index if item.index is not None else 0,
                item.name.lower(),
            )
        )
        return refs

    def delete_reference(self, filename: str) -> ReferenceFile:
        """Delete a single REFdeck-managed regular file inside `refds/`."""
        idx = validate_managed_filename(filename)
        target_path = self.storage_dir / filename

        with self._lock:
            with self._open_dir_fd() as dir_fd:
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

                return ReferenceFile(
                    name=filename,
                    index=idx,
                    relative_path=f"{self.storage_dir_name}/{filename}",
                    path=target_path,
                    size_bytes=st.st_size,
                    modified_at=st.st_mtime,
                )

    def rename_reference(self, old_name: str, new_name: str) -> ReferenceFile:
        """Safely rename a REFdeck-managed image inside `refds/` while preserving extension."""
        validate_managed_filename(old_name)
        target_name = resolve_rename_target(old_name, new_name)
        target_idx = validate_managed_filename(target_name)
        old_path = self.storage_dir / old_name
        target_path = self.storage_dir / target_name

        with self._lock:
            with self._open_dir_fd() as dir_fd:
                try:
                    src_st = (
                        os.stat(old_name, dir_fd=dir_fd, follow_symlinks=False)
                        if dir_fd is not None
                        else os.lstat(old_path)
                    )
                except FileNotFoundError as exc:
                    raise ReferenceNotFoundError("Reference file not found.") from exc
                except OSError as exc:
                    raise StorageUnavailableError("Unable to access reference file.") from exc

                if stat.S_ISLNK(src_st.st_mode) or not stat.S_ISREG(src_st.st_mode):
                    raise StorageSecurityError("Refusing to rename symbolic link or non-regular file.")

                if target_name == old_name:
                    return ReferenceFile(
                        name=target_name,
                        index=target_idx,
                        relative_path=f"{self.storage_dir_name}/{target_name}",
                        path=target_path,
                        size_bytes=src_st.st_size,
                        modified_at=src_st.st_mtime,
                    )

                # Reject collisions (including case-insensitive matches for Windows/macOS portability).
                scan_target: int | Path = (
                    dir_fd
                    if (dir_fd is not None and os.scandir in os.supports_fd)
                    else self.storage_dir
                )
                try:
                    with os.scandir(scan_target) as entries:
                        for entry in entries:
                            if entry.name == old_name:
                                continue
                            if entry.name == target_name or entry.name.lower() == target_name.lower():
                                raise ReferenceConflictError(
                                    f"A file named '{entry.name}' already exists."
                                )
                except OSError as exc:
                    raise StorageUnavailableError("Unable to inspect storage directory.") from exc

                case_only_change = target_name.lower() == old_name.lower()
                if not case_only_change:
                    try:
                        if dir_fd is not None:
                            os.stat(target_name, dir_fd=dir_fd, follow_symlinks=False)
                        else:
                            os.lstat(target_path)
                    except FileNotFoundError:
                        pass
                    except OSError as exc:
                        raise StorageUnavailableError("Unable to verify destination path.") from exc
                    else:
                        raise ReferenceConflictError(
                            f"A file named '{target_name}' already exists."
                        )

                linked = False
                if not case_only_change and hasattr(os, "link"):
                    try:
                        if dir_fd is not None and os.link in os.supports_dir_fd:
                            os.link(old_name, target_name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
                        else:
                            os.link(old_path, target_path)
                        linked = True
                    except FileExistsError as exc:
                        raise ReferenceConflictError(
                            f"A file named '{target_name}' already exists."
                        ) from exc
                    except OSError as exc:
                        if exc.errno not in _LINK_FALLBACK_ERRNOS:
                            if exc.errno == errno.ENOSPC:
                                raise StorageFullError("Insufficient disk space while renaming.") from exc
                            if exc.errno in (errno.EACCES, errno.EROFS):
                                raise StorageUnavailableError("Storage directory is not writable.") from exc
                            raise StorageError("Unable to rename reference file.") from exc

                if linked:
                    try:
                        if dir_fd is not None:
                            os.unlink(old_name, dir_fd=dir_fd)
                        else:
                            old_path.unlink()
                    except OSError as exc:
                        try:
                            if dir_fd is not None:
                                os.unlink(target_name, dir_fd=dir_fd)
                            else:
                                target_path.unlink(missing_ok=True)
                        except OSError:
                            pass
                        raise StorageError("Unable to complete file rename.") from exc
                else:
                    try:
                        if dir_fd is not None and os.rename in os.supports_dir_fd:
                            os.rename(old_name, target_name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
                        else:
                            os.rename(old_path, target_path)
                    except FileExistsError as exc:
                        raise ReferenceConflictError(
                            f"A file named '{target_name}' already exists."
                        ) from exc
                    except OSError as exc:
                        if exc.errno == errno.ENOSPC:
                            raise StorageFullError("Insufficient disk space while renaming.") from exc
                        if exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
                            raise StorageUnavailableError("Storage directory is not writable.") from exc
                        raise StorageError("Unable to rename reference file.") from exc

                try:
                    final_st = (
                        os.stat(target_name, dir_fd=dir_fd, follow_symlinks=False)
                        if dir_fd is not None
                        else os.lstat(target_path)
                    )
                except OSError as exc:
                    raise StorageError("Renamed file could not be verified.") from exc

                if stat.S_ISLNK(final_st.st_mode) or not stat.S_ISREG(final_st.st_mode):
                    raise StorageSecurityError("Renamed target failed file integrity check.")

                return ReferenceFile(
                    name=target_name,
                    index=target_idx,
                    relative_path=f"{self.storage_dir_name}/{target_name}",
                    path=target_path,
                    size_bytes=final_st.st_size,
                    modified_at=final_st.st_mtime,
                )
