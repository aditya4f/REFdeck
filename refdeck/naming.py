"""Smart filename classification and sanitization for uploaded reference images."""

from __future__ import annotations

from pathlib import PurePosixPath, PureWindowsPath
import re

_VOWELS = frozenset("aeiouyAEIOUY")

# Generic, camera, screenshot, messaging, or placeholder tokens that do not describe content.
_GENERIC_TOKENS = frozenset(
    {
        "img",
        "image",
        "images",
        "pic",
        "pics",
        "picture",
        "pictures",
        "photo",
        "photos",
        "dsc",
        "dscn",
        "dcim",
        "pxl",
        "mvimg",
        "vid",
        "svid",
        "rec",
        "cam",
        "camera",
        "burst",
        "pano",
        "screenshot",
        "screenshots",
        "screencap",
        "screen",
        "capture",
        "snap",
        "snapshot",
        "shot",
        "untitled",
        "unnamed",
        "unknown",
        "file",
        "files",
        "upload",
        "uploaded",
        "attachment",
        "media",
        "download",
        "downloads",
        "temp",
        "tmp",
        "paste",
        "pasted",
        "clipboard",
        "received",
        "whatsapp",
        "signal",
        "telegram",
        "messenger",
        "viber",
        "line",
        "fb",
        "ig",
        "snapchat",
        "ref",
        "copy",
        "new",
        "scan",
        "edited",
        "from",
        "at",
        "am",
        "pm",
        "wa",
        "final",
    }
)

# Meaningful short tech/UI abbreviations (2-3 letters) that should not be flagged as gibberish.
_KNOWN_SHORT_TERMS = frozenset(
    {
        "ui",
        "ux",
        "id",
        "db",
        "qa",
        "ci",
        "cd",
        "pr",
        "hr",
        "vr",
        "ar",
        "ai",
        "ml",
        "os",
        "io",
        "ip",
        "js",
        "ts",
        "py",
        "go",
        "rs",
        "md",
        "v1",
        "v2",
        "v3",
        "v4",
        "v5",
        "2d",
        "3d",
        "4k",
        "api",
        "app",
        "cli",
        "css",
        "dom",
        "env",
        "err",
        "faq",
        "fix",
        "git",
        "gui",
        "hex",
        "jwt",
        "key",
        "log",
        "map",
        "nav",
        "new",
        "old",
        "pdf",
        "pop",
        "pro",
        "rgb",
        "sdk",
        "sql",
        "ssh",
        "svg",
        "tab",
        "tag",
        "tip",
        "top",
        "tty",
        "url",
        "web",
        "xml",
    }
)

_WINDOWS_RESERVED_STEMS = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)

_UUID_RE = re.compile(
    r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$", re.IGNORECASE
)
_CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def sanitize_stem(original_filename: str | None) -> str | None:
    """Extract and strictly sanitize a safe filename stem from an untrusted upload name."""
    if not original_filename:
        return None

    base = PureWindowsPath(original_filename).name
    base = PurePosixPath(base).name
    if not base or base in (".", ".."):
        return None

    # Strip only the final file extension if there is a non-dot prefix.
    if base.startswith(".") and base.count(".") == 1:
        return None
    stem = PurePosixPath(base).stem

    # Replace whitespace/dots with underscores and strip unsafe characters.
    cleaned = re.sub(r"[\s.]+", "_", stem)
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "", cleaned)
    cleaned = re.sub(r"_{2,}", "_", cleaned)
    cleaned = re.sub(r"-{2,}", "-", cleaned)
    cleaned = cleaned.strip("_-")

    if not cleaned:
        return None
    if cleaned.lower().startswith("refdeck_tmp"):
        return None
    if cleaned.lower() in _WINDOWS_RESERVED_STEMS:
        return None

    cleaned = cleaned[:80].rstrip("_-")
    if not cleaned or not cleaned[0].isalnum():
        return None
    return cleaned


def _split_subtokens(token: str) -> list[str]:
    """Split camelCase/PascalCase token into readable sub-tokens."""
    return [part for part in _CAMEL_BOUNDARY_RE.split(token) if part]


def _has_excessive_consonant_run(word: str, limit: int = 5) -> bool:
    """Return True if word contains >= `limit` consecutive non-vowel letters."""
    run = 0
    for ch in word:
        if ch.isalpha() and ch not in _VOWELS:
            run += 1
            if run >= limit:
                return True
        else:
            run = 0
    return False


def _is_meaningful_token(token: str) -> bool:
    """Heuristic check for whether an individual token looks like a human word/term."""
    lower = token.lower()
    if lower in _GENERIC_TOKENS:
        return False
    if lower in _KNOWN_SHORT_TERMS:
        return True
    if re.fullmatch(r"\d+", lower):
        return False

    # Generic prefixes followed directly by digits (e.g. img01, wa0001, ref1, pic2).
    m_pref = re.fullmatch(r"([a-z]+)\d+", lower)
    if m_pref and m_pref.group(1) in _GENERIC_TOKENS:
        return False

    # Pure hex tokens of length >= 6 (e.g. deadbeef, a4f9c2) look machine-generated.
    if len(lower) >= 6 and re.fullmatch(r"[0-9a-f]+", lower):
        return False

    subtokens = _split_subtokens(token)
    if len(subtokens) >= 4 and sum(1 for p in subtokens if len(p) <= 2) >= 3:
        # Alternating random case noise like xYzAbCdE.
        return False

    for sub in subtokens:
        sub_l = sub.lower()
        if sub_l in _GENERIC_TOKENS:
            continue
        if sub_l in _KNOWN_SHORT_TERMS:
            return True

        has_alpha = any(c.isalpha() for c in sub_l)
        has_digit = any(c.isdigit() for c in sub_l)
        if has_alpha and has_digit:
            # Allow simple version/tier tags like v2, step2, page10, arm64; reject random mixed IDs.
            if not re.fullmatch(r"[a-z]{2,8}\d{1,2}", sub_l):
                return False

        if sub_l.isalpha():
            if len(sub_l) < 3:
                continue
            if not any(c in _VOWELS for c in sub_l):
                return False
            if _has_excessive_consonant_run(sub_l, limit=5):
                return False
            return True

    return False


def should_rename_filename(original_filename: str | None) -> bool:
    """Return True if the upload filename looks random/generic and should become refN.ext."""
    stem = sanitize_stem(original_filename)
    if stem is None:
        return True

    lower = stem.lower()
    if len(stem) < 3:
        return True
    if _UUID_RE.fullmatch(lower):
        return True
    if re.fullmatch(r"\d+", stem):
        return True
    if re.fullmatch(r"\d{4}[-_]?\d{2}[-_]?\d{2}(?:[-_]\d+)*", stem):
        return True

    hex_compact = re.sub(r"[-_]", "", lower)
    if len(hex_compact) >= 8 and re.fullmatch(r"[0-9a-f]+", hex_compact):
        return True

    tokens = [tok for tok in re.split(r"[_-]+", stem) if tok]
    if not tokens:
        return True

    # Reject filenames dominated by digits (e.g. received_8472910472_12).
    digit_count = sum(1 for ch in stem if ch.isdigit())
    alpha_count = sum(1 for ch in stem if ch.isalpha())
    if alpha_count == 0 or (digit_count > alpha_count and digit_count >= 6):
        return True

    # Preserve only if at least one token is clearly meaningful and not random noise.
    meaningful_count = 0
    for tok in tokens:
        if _is_meaningful_token(tok):
            meaningful_count += 1
        elif not re.fullmatch(r"\d{1,4}", tok) and tok.lower() not in _GENERIC_TOKENS:
            # An unrecognized random gibberish token alongside text -> check carefully:
            # e.g. "xk9m2p" alone fails, and "img_xk9m2p" has meaningful_count == 0 anyway.
            pass

    return meaningful_count == 0


def resolve_target_stem(
    original_filename: str | None,
    rename_enabled: bool,
) -> str | None:
    """Return a safe stem to preserve, or None to use sequential refN naming."""
    stem = sanitize_stem(original_filename)
    if stem is None:
        return None
    if not rename_enabled:
        return stem
    if should_rename_filename(original_filename):
        return None
    return stem
