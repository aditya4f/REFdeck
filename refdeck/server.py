"""Standard-library local HTTP server and security enforcement for REFdeck."""

from __future__ import annotations

from dataclasses import replace as dataclass_replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
import json
import os
from pathlib import Path
import socket
from typing import Any, Callable
from urllib.parse import parse_qs, unquote, urlsplit

from refdeck import __version__
from refdeck.commands_config import (
    ACTION_DESCRIPTIONS,
    ACTION_ORDER,
    CommandConfigError,
    load_commands_config,
)
from refdeck.config import (
    ACCEPT_MIME_TYPES,
    DEFAULT_MAX_TEXT_PREVIEW_BYTES,
    FORMAT_TO_MIME,
    PREVIEWABLE_IMAGE_FORMATS,
    RefdeckConfig,
    load_user_settings,
    reset_user_settings,
    save_user_settings,
)
from refdeck.multipart import MultipartError, parse_multipart_stream
from refdeck.security import (
    SECURITY_HEADERS,
    extract_request_token,
    validate_browser_origin,
    validate_host_header,
    validate_page_request,
    verify_session_token,
)
from refdeck.storage import (
    InvalidReferenceNameError,
    ReferenceConflictError,
    ReferenceFile,
    ReferenceNotFoundError,
    StorageError,
    StorageFullError,
    StorageManager,
    StorageSecurityError,
    StorageUnavailableError,
    ensure_agent_ignore,
    ensure_gitignore,
)
from refdeck.uploader import UploadError, UploadItemError, UploadProcessor

UploadCallback = Callable[[list[ReferenceFile]], Any]
UploadErrorCallback = Callable[[list[UploadItemError]], Any]
RenameCallback = Callable[[str, ReferenceFile], Any]
DeleteCallback = Callable[[list[ReferenceFile]], Any]

_ALLOWED_STATIC_ASSETS: dict[str, str] = {
    "style.css": "text/css; charset=utf-8",
    "theme.js": "application/javascript; charset=utf-8",
    "app.js": "application/javascript; charset=utf-8",
}


def _load_web_asset(filename: str) -> bytes:
    """Load bundled static web asset bytes from the installed package or repo path."""
    try:
        pkg_file = resources.files("refdeck").joinpath("web", filename)
        if pkg_file.is_file():
            return pkg_file.read_bytes()
    except (FileNotFoundError, ModuleNotFoundError, OSError):
        pass

    local_path = Path(__file__).resolve().parent / "web" / filename
    if local_path.is_file():
        return local_path.read_bytes()

    raise FileNotFoundError(f"Bundled web asset missing: {filename}")


def _reference_to_dict(ref: ReferenceFile) -> dict[str, Any]:
    """Serialize ReferenceFile metadata for authenticated API responses."""
    stem = Path(ref.name).stem
    md_ref = (
        f"![{stem}]({ref.relative_path})"
        if ref.fmt in PREVIEWABLE_IMAGE_FORMATS
        else f"[{ref.name}]({ref.relative_path})"
    )
    return {
        "name": ref.name,
        "ref_key": ref.ref_key,
        "group": ref.group,
        "format": ref.fmt,
        "relative_path": ref.relative_path,
        "path": str(ref.path),
        "markdown": md_ref,
        "size_bytes": ref.size_bytes,
        "modified_at": ref.modified_at,
    }


class RefdeckHTTPServer(ThreadingHTTPServer):
    """Multi-threaded localhost HTTP server using Python's standard library."""

    daemon_threads = True
    request_queue_size = 64

    def __init__(
        self,
        config: RefdeckConfig,
        storage: StorageManager,
        uploader: UploadProcessor,
        on_upload: UploadCallback | None = None,
        on_upload_error: UploadErrorCallback | None = None,
        on_rename: RenameCallback | None = None,
        on_delete: DeleteCallback | None = None,
        prebound_socket: socket.socket | None = None,
    ) -> None:
        self.config = config
        self.storage = storage
        self.uploader = uploader
        self.on_upload = on_upload
        self.on_upload_error = on_upload_error
        self.on_rename = on_rename
        self.on_delete = on_delete
        self.allow_reuse_address = os.name == "posix"

        if prebound_socket is not None:
            super().__init__(
                (config.host, config.port),
                RefdeckRequestHandler,
                bind_and_activate=False,
            )
            prebound_socket.setblocking(True)
            self.socket = prebound_socket
            self.server_address = self.socket.getsockname()
            self.socket.listen(self.request_queue_size)
        else:
            super().__init__(
                (config.host, config.port),
                RefdeckRequestHandler,
                bind_and_activate=True,
            )

        actual_port = int(self.server_address[1])
        if actual_port != self.config.port:
            self.config = dataclass_replace(self.config, port=actual_port)

    def handle_error(self, request: Any, client_address: Any) -> None:
        """Suppress noisy socket tracebacks on abrupt client disconnects."""
        return None

    def server_close(self) -> None:
        """Close listening socket and clean up any temporary upload files."""
        try:
            super().server_close()
        finally:
            self.storage.cleanup_temp_files()


class RefdeckRequestHandler(BaseHTTPRequestHandler):
    """HTTP/1.1 handler enforcing host, origin, authentication, and upload limits."""

    protocol_version = "HTTP/1.1"
    server_version = "REFdeck"
    sys_version = ""
    server: RefdeckHTTPServer

    def setup(self) -> None:
        self.timeout = self.server.config.request_timeout_seconds
        super().setup()

    def log_message(self, format: str, *args: Any) -> None:
        """Silence access logs so session tokens never appear in server output."""
        return None

    def __getattr__(self, name: str) -> Any:
        if name.startswith("do_") and len(name) > 3:
            method = name[3:]
            return lambda: self._dispatch_request(method)
        raise AttributeError(name)

    def _send_bytes(
        self,
        status_code: int,
        body: bytes,
        content_type: str,
        *,
        head_only: bool = False,
        extra_headers: dict[str, str] | None = None,
        close_conn: bool = False,
    ) -> None:
        if close_conn:
            self.close_connection = True
        self.send_response(status_code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if close_conn:
            self.send_header("Connection", "close")
        for hdr_name, hdr_val in SECURITY_HEADERS.items():
            self.send_header(hdr_name, hdr_val)
        if extra_headers:
            for hdr_name, hdr_val in extra_headers.items():
                self.send_header(hdr_name, hdr_val)
        self.end_headers()
        if not head_only and body:
            self.wfile.write(body)

    def _send_json(
        self,
        status_code: int,
        payload: dict[str, Any],
        *,
        head_only: bool = False,
        extra_headers: dict[str, str] | None = None,
        close_conn: bool = False,
    ) -> None:
        body = json.dumps(payload).encode("utf-8")
        self._send_bytes(
            status_code,
            body,
            "application/json; charset=utf-8",
            head_only=head_only,
            extra_headers=extra_headers,
            close_conn=close_conn,
        )

    def _drain_discard_body(self) -> None:
        """Close connection safely when rejecting unauthenticated/invalid requests with bodies."""
        self.close_connection = True

    def _read_json_body(self, max_bytes: int = 8192) -> dict[str, Any]:
        """Read and parse a small bounded JSON request body."""
        raw_cl = self.headers.get("Content-Length")
        if raw_cl is None:
            raise ValueError("Missing Content-Length header.")
        try:
            length = int(raw_cl.strip())
        except ValueError as exc:
            raise ValueError("Invalid Content-Length header.") from exc
        if length < 0 or length > max_bytes:
            raise ValueError("JSON payload size out of bounds.")
        raw = self.rfile.read(length) if length > 0 else b"{}"
        if len(raw) != length:
            raise ValueError("Incomplete request body.")
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("Invalid JSON payload.") from exc
        if not isinstance(parsed, dict):
            raise ValueError("Expected JSON object payload.")
        return parsed

    def _dispatch_request(self, method: str) -> None:
        config = self.server.config
        storage = self.server.storage
        expected_host_port = f"{config.host}:{config.port}"
        head_only = method == "HEAD"

        try:
            path = urlsplit(self.path).path

            if not validate_host_header(
                self.headers.get("Host"), expected_host_port, headers=self.headers
            ):
                self._send_json(
                    403,
                    {"detail": "Invalid Host header."},
                    head_only=head_only,
                    close_conn=True,
                )
                return

            is_api = path == "/api" or path.startswith("/api/")

            # Keep navigation Fetch-Metadata relaxed only for the unprivileged shell HTML.
            if is_api:
                origin_ok, origin_err = validate_browser_origin(
                    self.headers, config.origin, method=method
                )
            else:
                origin_ok, origin_err = validate_page_request(
                    self.headers,
                    config.origin,
                    method=method,
                    is_document=(path == "/"),
                )

            if not origin_ok:
                self._send_json(
                    403,
                    {"detail": origin_err or "Cross-origin request rejected."},
                    head_only=head_only,
                    close_conn=True,
                )
                return

            if is_api:
                candidate_token = extract_request_token(self.headers)
                if not verify_session_token(candidate_token, config.token):
                    self._send_json(
                        401,
                        {"detail": "Authentication required."},
                        head_only=head_only,
                        extra_headers={"WWW-Authenticate": "Bearer"},
                        close_conn=True,
                    )
                    return

            if path == "/":
                if method not in ("GET", "HEAD"):
                    self._send_json(405, {"detail": "Method not allowed."}, head_only=head_only)
                    return
                try:
                    html_bytes = _load_web_asset("index.html")
                except FileNotFoundError:
                    self._send_json(
                        500, {"detail": "Web interface unavailable."}, head_only=head_only
                    )
                    return
                self._send_bytes(
                    200,
                    html_bytes,
                    "text/html; charset=utf-8",
                    head_only=head_only,
                )
                return

            if path.startswith("/static/"):
                if method not in ("GET", "HEAD"):
                    self._send_json(405, {"detail": "Method not allowed."}, head_only=head_only)
                    return
                asset_name = path[len("/static/") :]
                media_type = _ALLOWED_STATIC_ASSETS.get(asset_name)
                if media_type is None:
                    self._send_json(404, {"detail": "Asset not found."}, head_only=head_only)
                    return
                try:
                    asset_bytes = _load_web_asset(asset_name)
                except FileNotFoundError:
                    self._send_json(404, {"detail": "Asset not found."}, head_only=head_only)
                    return
                self._send_bytes(200, asset_bytes, media_type, head_only=head_only)
                return

            if path == "/api/session":
                if method != "GET":
                    self._send_json(405, {"detail": "Method not allowed."})
                    return
                settings = load_user_settings()
                rename_enabled = (
                    config.rename_enabled
                    if config.rename_enabled is not None
                    else bool(settings["rename_enabled"])
                )
                try:
                    cmd_cfg = load_commands_config()
                    command_entries = [
                        {
                            "action": action,
                            "command": cmd_cfg.get_command(action),
                            "aliases": cmd_cfg.aliases.get(action, []),
                            "description": ACTION_DESCRIPTIONS.get(action, ""),
                        }
                        for action in ACTION_ORDER
                    ]
                except CommandConfigError:
                    command_entries = []
                self._send_json(
                    200,
                    {
                        "version": __version__,
                        "project_name": storage.project_dir.name,
                        "project_dir": str(storage.project_dir),
                        "storage_dir_name": storage.storage_dir_name,
                        "port": config.port,
                        "max_file_size_bytes": config.effective_max_file_size_bytes,
                        "max_files_per_request": config.effective_max_files_per_request,
                        "max_image_width": config.max_image_width,
                        "max_image_height": config.max_image_height,
                        "allowed_formats": ["PNG", "JPG", "WEBP", "GIF", "BMP", "SVG", "PDF", "TXT", "MD", "ZIP"],
                        "accept_mime_types": ACCEPT_MIME_TYPES,
                        "rename_enabled": rename_enabled,
                        "detect_duplicates": (
                            config.detect_duplicates
                            if config.detect_duplicates is not None
                            else bool(settings.get("detect_duplicates", False))
                        ),
                        "groups": storage.list_groups(),
                        "settings": settings,
                        "commands": command_entries,
                    },
                )
                return

            if path == "/api/config":
                if method == "GET":
                    self._send_json(200, {"settings": load_user_settings()})
                    return
                if method in ("POST", "PUT", "PATCH"):
                    try:
                        payload = self._read_json_body()
                        if payload.get("reset") is True:
                            new_settings = reset_user_settings()
                        else:
                            updates = payload.get("settings", payload)
                            if not isinstance(updates, dict) or not updates:
                                raise ValueError("No settings provided.")
                            new_settings = save_user_settings(updates)
                    except ValueError as exc:
                        self._send_json(400, {"detail": str(exc)})
                        return
                    # The running server keeps its storage folder until restarted.
                    restart_required = new_settings.get("storage_dir") != storage.storage_dir_name
                    self._send_json(
                        200,
                        {
                            "settings": new_settings,
                            "max_file_size_bytes": config.effective_max_file_size_bytes,
                            "max_files_per_request": config.effective_max_files_per_request,
                            "active_storage_dir": storage.storage_dir_name,
                            "restart_required": restart_required,
                        },
                    )
                    return
                self._send_json(405, {"detail": "Method not allowed."})
                return

            if path == "/api/actions/gitignore":
                if method != "POST":
                    self._send_json(405, {"detail": "Method not allowed."})
                    return
                gi_res = ensure_gitignore(
                    storage.project_dir, entry=f"{storage.storage_dir_name}/"
                )
                agent_res = ensure_agent_ignore(storage.project_dir, storage.storage_dir_name)
                self._send_json(
                    200,
                    {
                        "status": gi_res.status,
                        "warning": gi_res.warning,
                        "agent_ignore": {
                            "status": agent_res.status,
                            "warning": agent_res.warning,
                        },
                    },
                )
                return

            if path == "/api/actions/clean":
                if method != "POST":
                    self._send_json(405, {"detail": "Method not allowed."})
                    return
                try:
                    payload = self._read_json_body()
                except ValueError as exc:
                    self._send_json(400, {"detail": str(exc)})
                    return
                if payload.get("confirm") is not True:
                    self._send_json(400, {"detail": "Confirmation required to clear files."})
                    return
                try:
                    refs = storage.list_references()
                except StorageUnavailableError:
                    self._send_json(503, {"detail": "Storage directory unavailable."})
                    return
                except StorageError:
                    self._send_json(500, {"detail": "Unable to clean references."})
                    return
                deleted_refs: list[ReferenceFile] = []
                failed: list[dict[str, str]] = []
                for ref in refs:
                    try:
                        # Use the group-scoped key so grouped files resolve correctly.
                        deleted_refs.append(storage.delete_reference(ref.ref_key))
                    except ReferenceNotFoundError:
                        continue  # Already removed concurrently; nothing left to clean.
                    except StorageError as exc:
                        failed.append({"ref_key": ref.ref_key, "error": str(exc)})
                if deleted_refs and self.server.on_delete is not None:
                    try:
                        self.server.on_delete(deleted_refs)
                    except Exception:
                        pass
                if failed:
                    self._send_json(
                        500,
                        {
                            "detail": f"Unable to delete {len(failed)} reference(s).",
                            "deleted_count": len(deleted_refs),
                            "failed": failed,
                        },
                    )
                    return
                self._send_json(200, {"deleted_count": len(deleted_refs)})
                return

            if path == "/api/references":
                if method != "GET":
                    self._send_json(405, {"detail": "Method not allowed."})
                    return
                query_params = parse_qs(urlsplit(self.path).query)
                group_filter: str | None = None
                if "group" in query_params:
                    group_filter = query_params["group"][0]
                search_q = query_params.get("q", [""])[0]
                sort_by = query_params.get("sort", ["default"])[0].strip().lower()
                if sort_by not in ("default", "newest", "oldest", "name"):
                    sort_by = "default"
                try:
                    refs = storage.list_references(
                        group=group_filter, query=search_q, sort_by=sort_by  # type: ignore[arg-type]
                    )
                    groups = storage.list_groups()
                except InvalidReferenceNameError as exc:
                    self._send_json(400, {"detail": str(exc)})
                    return
                except StorageUnavailableError:
                    self._send_json(503, {"detail": "Storage directory unavailable."})
                    return
                except StorageError:
                    self._send_json(500, {"detail": "Unable to read references."})
                    return
                self._send_json(
                    200,
                    {
                        "references": [_reference_to_dict(ref) for ref in refs],
                        "groups": groups,
                    },
                )
                return

            if path == "/api/references/content":
                if method not in ("GET", "HEAD"):
                    self._send_json(405, {"detail": "Method not allowed."})
                    return
                self._handle_reference_content(head_only=head_only)
                return

            if path == "/api/upload":
                if method != "POST":
                    self._send_json(405, {"detail": "Method not allowed."}, close_conn=True)
                    return
                self._handle_upload()
                return

            if path == "/api/references/rename":
                if method != "POST":
                    self._send_json(405, {"detail": "Method not allowed."})
                    return
                self._handle_rename()
                return

            if path == "/api/references/move":
                if method != "POST":
                    self._send_json(405, {"detail": "Method not allowed."})
                    return
                self._handle_move()
                return

            if path.startswith("/api/references/"):
                if method != "DELETE":
                    self._send_json(405, {"detail": "Method not allowed."})
                    return
                raw_name = path[len("/api/references/") :]
                filename = unquote(raw_name)
                try:
                    deleted = storage.delete_reference(filename)
                except StorageError as exc:
                    self._send_storage_error(exc, "Unable to delete reference.")
                    return
                if self.server.on_delete is not None:
                    try:
                        self.server.on_delete([deleted])
                    except Exception:
                        pass
                self._send_json(200, {"deleted": _reference_to_dict(deleted)})
                return

            self._send_json(404, {"detail": "Not found."}, head_only=head_only)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception:
            try:
                self._send_json(
                    500,
                    {"detail": "Internal server error."},
                    head_only=head_only,
                    close_conn=True,
                )
            except OSError:
                self.close_connection = True

    def _send_storage_error(self, exc: StorageError, default_msg: str) -> None:
        if isinstance(exc, InvalidReferenceNameError):
            self._send_json(400, {"detail": str(exc)})
        elif isinstance(exc, ReferenceNotFoundError):
            self._send_json(404, {"detail": "Reference file not found."})
        elif isinstance(exc, ReferenceConflictError):
            self._send_json(409, {"detail": str(exc)})
        elif isinstance(exc, StorageSecurityError):
            self._send_json(403, {"detail": str(exc)})
        elif isinstance(exc, StorageFullError):
            self._send_json(507, {"detail": "Insufficient disk space."})
        elif isinstance(exc, StorageUnavailableError):
            self._send_json(503, {"detail": "Storage directory unavailable."})
        else:
            self._send_json(500, {"detail": default_msg})

    def _handle_reference_content(self, *, head_only: bool = False) -> None:
        query_params = parse_qs(urlsplit(self.path).query)
        ref_key = query_params.get("ref", [""])[0]
        if not ref_key:
            self._send_json(400, {"detail": "Missing 'ref' query parameter."})
            return

        max_bytes: int | None = None
        if "max_bytes" in query_params:
            try:
                requested = int(query_params["max_bytes"][0])
                max_bytes = max(1, min(requested, DEFAULT_MAX_TEXT_PREVIEW_BYTES))
            except ValueError:
                self._send_json(400, {"detail": "Invalid max_bytes parameter."})
                return

        try:
            ref, fd = self.server.storage.open_reference_for_read(ref_key)
        except StorageError as exc:
            self._send_storage_error(exc, "Unable to open reference file.")
            return

        truncated = False
        try:
            with os.fdopen(fd, "rb") as fh:
                if max_bytes is not None:
                    data = fh.read(max_bytes + 1)
                    if len(data) > max_bytes:
                        data = data[:max_bytes]
                        truncated = True
                else:
                    data = fh.read()
        except OSError:
            self._send_json(500, {"detail": "Unable to read reference content."})
            return

        media_type = FORMAT_TO_MIME.get(ref.fmt, "application/octet-stream")
        extra = {
            "Content-Disposition": f'inline; filename="{ref.name}"',
            "Content-Security-Policy": "default-src 'none'; sandbox",
        }
        if truncated:
            extra["X-REFdeck-Truncated"] = "1"
        self._send_bytes(200, data, media_type, head_only=head_only, extra_headers=extra)

    def _handle_move(self) -> None:
        try:
            payload = self._read_json_body()
        except ValueError as exc:
            self._send_json(400, {"detail": str(exc)})
            return

        ref_key = payload.get("ref_key") or payload.get("old_name")
        target_group = payload.get("group", "")
        if not isinstance(ref_key, str) or not isinstance(target_group, str):
            self._send_json(400, {"detail": "'ref_key' and 'group' must be strings."})
            return

        try:
            moved = self.server.storage.move_reference(ref_key, target_group)
        except StorageError as exc:
            self._send_storage_error(exc, "Unable to move reference.")
            return

        if self.server.on_rename is not None:
            try:
                self.server.on_rename(ref_key, moved)
            except Exception:
                pass
        self._send_json(200, {"moved": _reference_to_dict(moved)})

    def _handle_rename(self) -> None:
        try:
            payload = self._read_json_body()
        except ValueError as exc:
            self._send_json(400, {"detail": str(exc)})
            return

        old_name = payload.get("old_name") or payload.get("ref_key")
        new_name = payload.get("new_name")
        if not isinstance(old_name, str) or not isinstance(new_name, str):
            self._send_json(400, {"detail": "Both 'old_name' and 'new_name' must be strings."})
            return

        try:
            renamed = self.server.storage.rename_reference(old_name, new_name)
        except StorageError as exc:
            self._send_storage_error(exc, "Unable to rename reference.")
            return

        if self.server.on_rename is not None:
            try:
                self.server.on_rename(old_name, renamed)
            except Exception:
                pass

        self._send_json(200, {"renamed": _reference_to_dict(renamed)})

    def _notify_upload_errors(self, errors: list[UploadItemError]) -> None:
        if errors and self.server.on_upload_error is not None:
            try:
                self.server.on_upload_error(errors)
            except Exception:
                pass

    def _handle_upload(self) -> None:
        # Snapshot live limits once so parsing and validation agree for this request.
        config = self.server.config.pinned()
        storage = self.server.storage

        transfer_encoding = (self.headers.get("Transfer-Encoding") or "").lower()
        chunked = "chunked" in transfer_encoding

        content_length: int | None = None
        raw_cl = self.headers.get("Content-Length")
        if raw_cl is not None:
            try:
                content_length = int(raw_cl.strip())
            except ValueError:
                msg = "Invalid Content-Length header."
                self._notify_upload_errors([UploadItemError("request", msg, 400)])
                self._send_json(400, {"detail": msg}, close_conn=True)
                return
            if content_length < 0:
                msg = "Invalid Content-Length header."
                self._notify_upload_errors([UploadItemError("request", msg, 400)])
                self._send_json(400, {"detail": msg}, close_conn=True)
                return
            if content_length > config.max_request_bytes:
                drain_remaining = min(content_length, 256 * 1024)
                while drain_remaining > 0:
                    chunk = self.rfile.read(min(65536, drain_remaining))
                    if not chunk:
                        break
                    drain_remaining -= len(chunk)
                msg = "Upload payload exceeds request size limit."
                self._notify_upload_errors([UploadItemError("request", msg, 413)])
                self._send_json(413, {"detail": msg}, close_conn=True)
                return

        try:
            parts = parse_multipart_stream(
                stream=self.rfile,
                content_type=self.headers.get("Content-Type"),
                content_length=content_length,
                chunked=chunked,
                storage=storage,
                max_file_size_bytes=config.effective_max_file_size_bytes,
                max_files_per_request=config.effective_max_files_per_request,
                max_request_bytes=config.max_request_bytes,
            )
        except MultipartError as exc:
            self._notify_upload_errors([UploadItemError("request", str(exc), exc.status_code)])
            self._send_json(exc.status_code, {"detail": str(exc)}, close_conn=True)
            return
        except StorageFullError:
            msg = "Insufficient disk space during upload."
            self._notify_upload_errors([UploadItemError("request", msg, 507)])
            self._send_json(507, {"detail": msg}, close_conn=True)
            return
        except StorageUnavailableError:
            msg = "Storage directory is currently unavailable."
            self._notify_upload_errors([UploadItemError("request", msg, 503)])
            self._send_json(503, {"detail": msg}, close_conn=True)
            return
        except (TimeoutError, socket.timeout):
            msg = "Upload request timed out."
            self._notify_upload_errors([UploadItemError("request", msg, 408)])
            self._send_json(408, {"detail": msg}, close_conn=True)
            return

        if not parts:
            msg = "No image files provided."
            self._notify_upload_errors([UploadItemError("request", msg, 400)])
            self._send_json(400, {"detail": msg})
            return

        query_params = parse_qs(urlsplit(self.path).query)
        target_group = query_params.get("group", [""])[0]
        dup_param = query_params.get("detect_duplicates", [""])[0].strip().lower()
        detect_dupes: bool | None = None
        if dup_param in ("1", "true", "on", "yes"):
            detect_dupes = True
        elif dup_param in ("0", "false", "off", "no"):
            detect_dupes = False

        try:
            result = self.server.uploader.process_parsed_parts(
                parts, group=target_group, detect_duplicates=detect_dupes, config=config
            )
        except InvalidReferenceNameError as exc:
            self._notify_upload_errors([UploadItemError("request", str(exc), 400)])
            self._send_json(400, {"detail": str(exc)})
            return
        except UploadError as exc:
            self._notify_upload_errors([UploadItemError("request", str(exc), exc.status_code)])
            self._send_json(exc.status_code, {"detail": str(exc)})
            return

        if result.uploaded and self.server.on_upload is not None:
            try:
                self.server.on_upload(result.uploaded)
            except Exception:
                pass

        if result.errors:
            self._notify_upload_errors(result.errors)

        uploaded_payload = [_reference_to_dict(ref) for ref in result.uploaded]
        duplicates_payload = [
            {
                "original_name": item.original_name,
                "existing": _reference_to_dict(item.existing),
            }
            for item in result.duplicates
        ]
        errors_payload = [
            {
                "original_name": err.original_name,
                "error": err.error,
                "status_code": err.status_code,
            }
            for err in result.errors
        ]

        if not result.uploaded and not result.duplicates and result.errors:
            codes = {err.status_code for err in result.errors}
            status_code = next(iter(codes)) if len(codes) == 1 else 400
            self._send_json(
                status_code,
                {
                    "detail": result.errors[0].error,
                    "uploaded": [],
                    "duplicates": [],
                    "errors": errors_payload,
                },
            )
            return

        self._send_json(
            200,
            {
                "uploaded": uploaded_payload,
                "duplicates": duplicates_payload,
                "errors": errors_payload,
            },
        )


def create_server(
    config: RefdeckConfig,
    storage: StorageManager | None = None,
    on_upload: UploadCallback | None = None,
    on_upload_error: UploadErrorCallback | None = None,
    on_rename: RenameCallback | None = None,
    on_delete: DeleteCallback | None = None,
    prebound_socket: socket.socket | None = None,
) -> RefdeckHTTPServer:
    """Create and configure a RefdeckHTTPServer bound exclusively to localhost."""
    storage_manager = storage or StorageManager(
        project_dir=config.project_dir,
        storage_dir_name=config.storage_dir_name,
    )
    uploader = UploadProcessor(storage=storage_manager, config=config)
    return RefdeckHTTPServer(
        config=config,
        storage=storage_manager,
        uploader=uploader,
        on_upload=on_upload,
        on_upload_error=on_upload_error,
        on_rename=on_rename,
        on_delete=on_delete,
        prebound_socket=prebound_socket,
    )
