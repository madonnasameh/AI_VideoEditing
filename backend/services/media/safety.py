"""Identifier and client-filename safety.
Client filenames are display metadata only. Stored files are named by this application
(``source.<ext>``) inside a directory named by a generated id, so a hostile filename can
never influence a filesystem path.
"""
from __future__ import annotations
import re
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path
from backend.services.media.errors import (InvalidIdentifier, MalformedUpload, UnsafeInput)

_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")  # Allow 1-64 alphanumeric characters, underscores, or hyphens for project IDs
_VIDEO_ID_RE = re.compile(r"^vid_[0-9a-f]{32}$")  # Enforce exact 'vid_' prefix followed by a 32-character lowercase hex UUID
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]+:")  # Match URI schemes (e.g., "http:", "file:", "javascript:") at the start of a string
_UNSAFE_NAME_CHARS_RE = re.compile(r"[^\w.\- ()]", re.UNICODE)  # Match any character NOT in the safe allowlist (Unicode word chars, dot, hyphen, space, parens)
_EXT_RE = re.compile(r"^\.[a-z0-9]{1,8}$")  # Match a valid file extension: a leading dot followed by 1-8 lowercase alphanumeric chars

PLAYLIST_EXTENSIONS = frozenset(
    {".m3u", ".m3u8", ".pls", ".asx", ".xspf", ".mpd", ".sdp", ".ffconcat", ".txt", ".url", ".json", ".xml"}
)
MAX_DISPLAY_NAME_CHARS = 100


def validate_project_id(value: str) -> str:
    """Validate that a project identifier matches the allowed format.
    Args:
        value: The untrusted project ID string to validate.
    Returns:
        The validated project ID string unchanged.
    Raises:
        InvalidIdentifier: If ``value`` is not a string or fails regex validation.
    """
    if not isinstance(value, str) or not _PROJECT_ID_RE.fullmatch(value):
        raise InvalidIdentifier(detail="bad project id")
    return value


def validate_video_id(value: str) -> str:
    """Validate that a video identifier matches the ``vid_<32-hex>`` format.
    Args:
        value: The untrusted video ID string to validate.
    Returns:
        The validated video ID string unchanged.
    Raises:
        InvalidIdentifier: If ``value`` is not a string or fails regex validation.
    """
    if not isinstance(value, str) or not _VIDEO_ID_RE.fullmatch(value):
        raise InvalidIdentifier(detail="bad video id")
    return value


def new_video_id() -> str:
    """Return a new random video id (``vid_`` + 32 hex characters)."""
    return f"vid_{uuid.uuid4().hex}"


@dataclass(frozen=True)
class ClientName:
    """Immutable container for a sanitized client filename and its extension"""
    display_name: str  # safe to store and show; never used for paths
    extension: str  # lower-case ".mp4" style, or "" when absent or unusable


def check_client_filename(raw: str | None) -> ClientName:
    """Reject URL- and playlist-like names; otherwise return a sanitized display name.
    Path components (``../``, ``C:\\``) are neutralized by keeping only the final segment.
    """
    # Provide a safe fallback if no filename was supplied
    if raw is None or raw == "":
        return ClientName("upload", "")

    # Reject NUL bytes to prevent C-string truncation exploits
    if "\x00" in raw:
        raise MalformedUpload(detail="NUL in filename")

    # Reject inputs that look like URLs or URI schemes (e.g., "https://...", "file:...")
    candidate = raw.strip()
    if "://" in candidate or _SCHEME_RE.match(candidate):
        raise UnsafeInput(detail="filename looks like a URL")

    # Neutralize path traversal (e.g., "../../etc/passwd" or "C:\\temp\\file") by keeping only the final path component
    name = re.split(r"[\\/]", candidate)[-1]
    name = unicodedata.normalize("NFKC", name)
    name = "".join(ch for ch in name if unicodedata.category(ch)[0] != "C")
    name = _UNSAFE_NAME_CHARS_RE.sub("_", name).strip(" .")
    if not name:
        name = "upload"

    # Extract and validate the file extension; block risky playlist/manifest formats
    suffix = Path(name).suffix.lower()
    extension = suffix if _EXT_RE.fullmatch(suffix) else ""
    if extension in PLAYLIST_EXTENSIONS:
        raise UnsafeInput(detail=f"playlist-like extension {extension}")

    # Truncate overly long filenames while preserving the validated extension.
    if len(name) > MAX_DISPLAY_NAME_CHARS:
        stem = name[: MAX_DISPLAY_NAME_CHARS - len(extension)]
        name = stem + extension
    return ClientName(name, extension)


def safe_join(base: Path, *parts: str) -> Path:
    """Join ``parts`` under ``base`` and verify the result stays inside ``base``.
    Protects against directory traversal attacks using ``..`` segments or symlinks"""
    base_resolved = base.resolve()
    target = base_resolved.joinpath(*parts).resolve()
    if not target.is_relative_to(base_resolved):
        raise InvalidIdentifier(detail="path escapes base directory")
    return target
