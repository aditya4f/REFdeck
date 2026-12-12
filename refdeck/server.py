"""Standard-library local HTTP server and security enforcement for REFdeck."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
import json
import os
from pathlib import Path
import socket
from typing import Any, Callable
from urllib.parse import unquote, urlsplit

from refdeck import __version__
from refdeck.commands_config import (
    ACTION_DESCRIPTIONS,
    ACTION_ORDER,
    CommandConfigError,
    load_commands_config,
)
from refdeck.config import (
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
    ensure_gitignore,
)
from refdeck.uploader import UploadError, UploadItemError, UploadProcessor

UploadCallback = Callable[[list[ReferenceFile]], Any]
UploadErrorCallback = Callable[[list[UploadItemError]], Any]
RenameCallback = Callable[[str, ReferenceFile], Any]
DeleteCallback = Callable[[list[ReferenceFile]], Any]

_ALLOWED_STATIC_ASSETS: dict[str, str] = {
    "style.css": "text/css; charset=utf-8",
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
    return {
        "name": ref.name,
        "relative_path": ref.relative_path,
        "path": str(ref.path),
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
            self.config = RefdeckConfig(
                project_dir=self.config.project_dir,
                port=actual_port,
                token=self.config.token,
                host=self.config.host,
                storage_dir_name=self.config.storage_dir_name,
                max_file_size_bytes=self.config.max_file_size_bytes,
                max_files_per_request=self.config.max_files_per_request,
                max_image_width=self.config.max_image_width,
                max_image_height=self.config.max_image_height,
                max_image_pixels=self.config.max_image_pixels,
                max_concurrent_uploads=self.config.max_concurrent_uploads,
                request_timeout_seconds=self.config.request_timeout_seconds,
                rename_enabled=self.config.rename_enabled,
                allowed_formats=self.config.allowed_formats,
            )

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
                        "storage_dir_name": storage.storage_dir_name,
                        "port": config.port,
                        "max_file_size_bytes": config.effective_max_file_size_bytes,
                        "max_files_per_request": config.effective_max_files_per_request,
                        "max_image_width": config.max_image_width,
                        "max_image_height": config.max_image_height,
                        "allowed_formats": ["PNG", "JPG", "WEBP", "GIF", "BMP"],
                        "rename_enabled": rename_enabled,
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
                    self._send_json(
                        200,
                        {
                            "settings": new_settings,
                            "max_file_size_bytes": config.effective_max_file_size_bytes,
                            "max_files_per_request": config.effective_max_files_per_request,
                        },
                    )
                    return
                self._send_json(405, {"detail": "Method not allowed."})
                return

            if path == "/api/actions/gitignore":
                if method != "POST":
                    self._send_json(405, {"detail": "Method not allowed."})
                    return
                gi_res = ensure_gitignore(storage.project_dir)
                self._send_json(
                    200,
                    {"status": gi_res.status, "warning": gi_res.warning},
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
                    deleted_refs: list[ReferenceFile] = []
                    for ref in refs:
                        deleted_refs.append(storage.delete_reference(ref.name))
                except StorageUnavailableError:
                    self._send_json(503, {"detail": "Storage directory unavailable."})
                    return
                except StorageError:
                    self._send_json(500, {"detail": "Unable to clean references."})
                    return
                if deleted_refs and self.server.on_delete is not None:
                    try:
                        self.server.on_delete(deleted_refs)
                    except Exception:
                        pass
                self._send_json(200, {"deleted_count": len(deleted_refs)})
                return

            if path == "/api/references":
                if method != "GET":
                    self._send_json(405, {"detail": "Method not allowed."})
                    return
                try:
                    refs = storage.list_references()
                except StorageUnavailableError:
                    self._send_json(503, {"detail": "Storage directory unavailable."})
                    return
                except StorageError:
                    self._send_json(500, {"detail": "Unable to read references."})
                    return
                self._send_json(
                    200,
                    {"references": [_reference_to_dict(ref) for ref in refs]},
                )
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

            if path.startswith("/api/references/"):
                if method != "DELETE":
                    self._send_json(405, {"detail": "Method not allowed."})
                    return
                raw_name = path[len("/api/references/") :]
                filename = unquote(raw_name)
                try:
                    deleted = storage.delete_reference(filename)
                except InvalidReferenceNameError:
                    self._send_json(400, {"detail": "Invalid reference filename."})
                    return
                except ReferenceNotFoundError:
                    self._send_json(404, {"detail": "Reference file not found."})
                    return
                except StorageSecurityError:
                    self._send_json(400, {"detail": "Invalid reference file."})
                    return
                except StorageUnavailableError:
                    self._send_json(503, {"detail": "Storage directory unavailable."})
                    return
                except StorageError:
                    self._send_json(500, {"detail": "Unable to delete reference."})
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

    def _handle_rename(self) -> None:
        try:
            payload = self._read_json_body()
        except ValueError as exc:
            self._send_json(400, {"detail": str(exc)})
            return

        old_name = payload.get("old_name")
        new_name = payload.get("new_name")
        if not isinstance(old_name, str) or not isinstance(new_name, str):
            self._send_json(400, {"detail": "Both 'old_name' and 'new_name' must be strings."})
            return

        try:
            renamed = self.server.storage.rename_reference(old_name, new_name)
        except InvalidReferenceNameError as exc:
            self._send_json(400, {"detail": str(exc)})
            return
        except ReferenceNotFoundError:
            self._send_json(404, {"detail": "Reference file not found."})
            return
        except ReferenceConflictError as exc:
            self._send_json(409, {"detail": str(exc)})
            return
        except StorageSecurityError as exc:
            self._send_json(403, {"detail": str(exc)})
            return
        except StorageFullError:
            self._send_json(507, {"detail": "Insufficient disk space while renaming."})
            return
        except StorageUnavailableError:
            self._send_json(503, {"detail": "Storage directory unavailable."})
            return
        except StorageError:
            self._send_json(500, {"detail": "Unable to rename reference."})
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
        config = self.server.config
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

        try:
            result = self.server.uploader.process_parsed_parts(parts)
        except UploadError as exc:
            self._notify_upload_errors([UploadItemError("request", str(exc), exc.status_code)])
            self._send_json(exc.status_code, {"detail": str(exc)})
            return

        if result.uploaded and self.server.on_upload is not None:
            try:
                self.server.on_upload(result.uploaded)
            except Exception:
                # Terminal/clipboard reporting failure must never fail an upload.
                pass

        if result.errors:
            self._notify_upload_errors(result.errors)

        uploaded_payload = [_reference_to_dict(ref) for ref in result.uploaded]
        errors_payload = [
            {
                "original_name": err.original_name,
                "error": err.error,
                "status_code": err.status_code,
            }
            for err in result.errors
        ]

        if not result.uploaded and result.errors:
            codes = {err.status_code for err in result.errors}
            status_code = next(iter(codes)) if len(codes) == 1 else 400
            self._send_json(
                status_code,
                {
                    "detail": result.errors[0].error,
                    "uploaded": [],
                    "errors": errors_payload,
                },
            )
            return

        self._send_json(
            200,
            {
                "uploaded": uploaded_payload,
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
