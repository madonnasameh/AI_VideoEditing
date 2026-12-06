"""Content-based container detection (magic bytes). Extensions and MIME types are ignored so spoofed metadata cannot
trick downstream media processors (FFmpeg/FFprobe) into parsing text playlists or unsafe formats."""
from __future__ import annotations
from backend.services.media.errors import UnsafeInput, UnsupportedSignature
from backend.services.media.models import ContainerClass

HEAD_BYTES = 4096  # Number of leading bytes read from an upload stream for signature inspection
MIN_HEAD_BYTES = 12  # Minimum bytes required to evaluate all supported magic byte headers (AVI checks up to byte 12)

# ISO-BMFF boxes that may legitimately open an MP4/MOV file.
_ISOBMFF_FIRST_BOXES = {b"ftyp", b"moov", b"mdat", b"wide"}

# Text formats that FFmpeg would happily follow to other files or URLs.
_TEXT_MARKERS = (
    b"#extm3u",
    b"ffconcat",
    b"[playlist]",
    b"<?xml",
    b"<mpd",
    b"<asx",
    b"<playlist",
    b"v=0",
    b"file '",
    b"http://",
    b"https://",
)

# Allowed canonical file extensions associated with each verified container class.
CONTAINER_EXTENSIONS: dict[ContainerClass, frozenset[str]] = {
    ContainerClass.ISOBMFF: frozenset({".mp4", ".m4v", ".mov"}),
    ContainerClass.MATROSKA: frozenset({".mkv", ".webm"}),
    ContainerClass.AVI: frozenset({".avi"}),
}

# Demuxer forced on FFprobe/FFmpeg so a file can never be reinterpreted as, say, an HLS or concat playlist that references other files.
FORCED_DEMUXER: dict[ContainerClass, str] = {
    ContainerClass.ISOBMFF: "mov",
    ContainerClass.MATROSKA: "matroska",
    ContainerClass.AVI: "avi",
}

# Token expected inside ffprobe's ``format_name`` for each class.
EXPECTED_FORMAT_TOKEN: dict[ContainerClass, str] = {
    ContainerClass.ISOBMFF: "mov",
    ContainerClass.MATROSKA: "matroska",
    ContainerClass.AVI: "avi",
}


def _looks_like_text(head: bytes) -> bool:
    """Heuristically determine whether a byte buffer consists of plain text.
    Returns:
        ``True`` if ``head`` is non-empty, contains no NUL bytes, and at least 95% of
        its bytes are printable ASCII, standard whitespace, or high-bit UTF-8 bytes
    """
    # Empty buffers or buffers containing NUL bytes are treated as non-text/binary
    if not head or b"\x00" in head:
        return False

    # Count printable ASCII (32..126), tab/LF/CR (9, 10, 13), and UTF-8 bytes (>= 0x80)
    printable = sum(1 for b in head if 32 <= b < 127 or b in (9, 10, 13) or b >= 0x80)
    return printable / len(head) >= 0.95


def sniff_container(head: bytes) -> ContainerClass:
    """Identify the container from the first bytes of a file.
    Raises :class:`UnsafeInput` for playlist-like or text content and
    :class:`UnsupportedSignature` for anything unrecognized.
    """
    # Strip UTF-8 BOM and leading whitespace, then check for playlist/URL prefixes. This runs before MIN_HEAD_BYTES
    # so short malicious payloads are still rejected as UnsafeInput rather than merely UnsupportedSignature
    stripped = head.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if any(stripped.startswith(m) for m in _TEXT_MARKERS):
        raise UnsafeInput(detail="content looks like a playlist")  # even when very short

    if len(head) < MIN_HEAD_BYTES:
        raise UnsupportedSignature(detail=f"only {len(head)} bytes available")

    # ISOBMFF (MP4/M4V/MOV): bytes 0..4 are box size; bytes 4..8 are the 4CC box type
    if head[4:8] in _ISOBMFF_FIRST_BOXES:
        return ContainerClass.ISOBMFF

    # Matroska / WebM: starts with the 4-byte EBML header magic sequence
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return ContainerClass.MATROSKA

    # AVI: RIFF header at bytes 0..4, chunk size at 4..8, and "AVI " form type at 8..12
    if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return ContainerClass.AVI

    # Reject any remaining plain-text files (e.g., scripts, JSON, unknown manifests)
    if _looks_like_text(head):
        raise UnsafeInput(detail="content looks like text")

    # Reject unrecognized binary formats with a hex preview of the first 8 bytes
    raise UnsupportedSignature(detail=f"unknown signature {head[:8].hex()}")
