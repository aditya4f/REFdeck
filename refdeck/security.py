"""Security utilities: session tokens, origin/host validation, and headers."""

from __future__ import annotations

import hashlib
import hmac
from pathlib import PurePosixPath, PureWindowsPath
import re
import secrets
from typing import Mapping
from urllib.parse import urlsplit

TOKEN_HEADER_NAME = "X-REFdeck-Token"

SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Content-Security-Policy": (
        "default-src 'none'; "
        "script-src 'self'; "
        "style-src 'self'; "
        "connect-src 'self'; "
        "img-src 'self'; "
        "base-uri 'none'; "
        "form-action 'self'; "
        "frame-ancestors 'none'"
    ),
}

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f<>\"'`]")


def generate_session_token() -> str:
    """Generate a high-entropy URL-safe session token."""
    return secrets.token_urlsafe(32)


def token_fingerprint(token: str) -> str:
    """Return a short non-reversible SHA-256 prefix for safe diagnostics."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]


def verify_session_token(candidate: str | None, expected: str) -> bool:
    """Verify a candidate session token using constant-time comparison."""
    if not candidate or not expected:
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))


def extract_request_token(headers: Mapping[str, str]) -> str | None:
    """Extract session token exclusively from custom header or Bearer Authorization."""
    direct = headers.get(TOKEN_HEADER_NAME) or headers.get(TOKEN_HEADER_NAME.lower())
    if direct:
        return direct.strip()

    auth = headers.get("Authorization") or headers.get("authorization")
    if not auth:
        return None

    parts = auth.split(None, 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        token = parts[1].strip()
        return token if token else None
    return None


def _get_header_ci(headers: Mapping[str, str], name: str) -> str | None:
    """Case-insensitive header lookup for both HTTPMessage and plain dicts."""
    val = headers.get(name)
    if val is not None:
        return val
    target = name.lower()
    for k, v in headers.items():
        if k.lower() == target:
            return v
    return None


def _has_duplicate_header(headers: Mapping[str, str], name: str) -> bool:
    """Detect duplicate security-sensitive headers when HTTPMessage exposes get_all."""
    get_all = getattr(headers, "get_all", None)
    if callable(get_all):
        values = get_all(name)
        return bool(values and len(values) > 1)
    return False


def validate_host_header(
    host_header: str | None,
    expected_host_port: str,
    headers: Mapping[str, str] | None = None,
) -> bool:
    """Validate the HTTP Host header against the exact bound local host:port."""
    if headers is not None and _has_duplicate_header(headers, "Host"):
        return False
    if not host_header:
        return False
    return host_header.strip().lower() == expected_host_port.lower()


def validate_page_request(
    headers: Mapping[str, str],
    expected_origin: str,
    *,
    method: str = "GET",
    is_document: bool = True,
) -> tuple[bool, str | None]:
    """Validate Origin, Fetch Metadata, and Referer for static page/asset GET/HEAD requests.

    Permits legitimate top-level browser navigations (including `Sec-Fetch-Site: none`
    from address bars, bookmarks, and Android/Brave mobile intent launches) while
    blocking cross-site subresource fetches and iframe embedding attempts.
    """
    if _has_duplicate_header(headers, "Origin") or _has_duplicate_header(
        headers, "Sec-Fetch-Site"
    ):
        return False, "Malformed duplicate origin headers rejected."

    origin = _get_header_ci(headers, "Origin")
    if origin is not None:
        cleaned_origin = origin.strip()
        if not cleaned_origin or cleaned_origin == "null":
            return False, "Cross-origin or null Origin rejected."
        if cleaned_origin != expected_origin:
            return False, "Unexpected request Origin."

    sec_fetch_site = _get_header_ci(headers, "Sec-Fetch-Site")
    sec_fetch_mode = (_get_header_ci(headers, "Sec-Fetch-Mode") or "").strip().lower()
    sec_fetch_dest = (_get_header_ci(headers, "Sec-Fetch-Dest") or "").strip().lower()

    if sec_fetch_site is not None:
        cleaned_site = sec_fetch_site.strip().lower()
        if cleaned_site in ("same-origin", "none"):
            pass
        elif (
            is_document
            and method.upper() in ("GET", "HEAD")
            and sec_fetch_mode == "navigate"
            and sec_fetch_dest == "document"
        ):
            # Allow top-level link navigation into the unprivileged static HTML shell;
            # iframes (`Sec-Fetch-Dest: iframe`) and XHR/fetch remain blocked.
            pass
        else:
            return False, "Cross-site fetch metadata rejected."

    if not is_document:
        referer = _get_header_ci(headers, "Referer")
        if referer is not None:
            parsed = urlsplit(referer.strip())
            referer_origin = (
                f"{parsed.scheme}://{parsed.netloc}"
                if parsed.scheme and parsed.netloc
                else ""
            )
            if referer_origin != expected_origin:
                return False, "Unexpected Referer origin."

    return True, None


def validate_browser_origin(
    headers: Mapping[str, str],
    expected_origin: str,
    *,
    method: str = "POST",
) -> tuple[bool, str | None]:
    """Validate Origin, Sec-Fetch-Site, and Referer headers for API requests."""
    if _has_duplicate_header(headers, "Origin") or _has_duplicate_header(
        headers, "Sec-Fetch-Site"
    ):
        return False, "Malformed duplicate origin headers rejected."

    origin = _get_header_ci(headers, "Origin")
    if origin is not None:
        cleaned_origin = origin.strip()
        if not cleaned_origin or cleaned_origin == "null":
            return False, "Cross-origin or null Origin rejected."
        if cleaned_origin != expected_origin:
            return False, "Unexpected request Origin."

    sec_fetch_site = _get_header_ci(headers, "Sec-Fetch-Site")
    if sec_fetch_site is not None:
        cleaned_site = sec_fetch_site.strip().lower()
        if cleaned_site != "same-origin":
            return False, "Cross-site fetch metadata rejected."

    sec_fetch_mode = (_get_header_ci(headers, "Sec-Fetch-Mode") or "").strip().lower()
    if method.upper() not in ("GET", "HEAD") and sec_fetch_mode == "navigate":
        return False, "Navigation requests cannot invoke state-changing APIs."

    referer = _get_header_ci(headers, "Referer")
    if referer is not None:
        parsed = urlsplit(referer.strip())
        referer_origin = (
            f"{parsed.scheme}://{parsed.netloc}"
            if parsed.scheme and parsed.netloc
            else ""
        )
        if referer_origin != expected_origin:
            return False, "Unexpected Referer origin."

    return True, None


def sanitize_display_filename(filename: str | None) -> str:
    """Sanitize an untrusted client filename strictly for UI error/display labels."""
    if not filename:
        return "unnamed"
    base = PureWindowsPath(filename).name
    base = PurePosixPath(base).name
    cleaned = _CONTROL_CHARS_RE.sub("", base).strip()
    if not cleaned or cleaned in (".", ".."):
        return "unnamed"
    return cleaned[:120]
