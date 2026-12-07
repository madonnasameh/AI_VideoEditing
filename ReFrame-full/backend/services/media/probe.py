"""FFprobe invocation and parsing. Parsing is pure so it can be tested without FFmpeg."""
from __future__ import annotations
import json
import math
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path
from typing import Any
from backend.services.media.config import IngestConfig
from backend.services.media.errors import CorruptMedia
from backend.services.media.models import (AudioStreamInfo, ContainerClass, MediaWarning, VideoStreamInfo)
from backend.services.media.proc import resolve_tool, run_tool
from backend.services.media.signatures import FORCED_DEMUXER


# ---- conversions -----
def seconds_to_ms(value: Any) -> int | None:
    """Decimal seconds string to integer milliseconds, half-up. ``None`` for N/A"""
    if value in (None, "", "N/A"):
        return None
    try:
        ms = (Decimal(str(value)) * 1000).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return None
    return int(ms)


def pts_to_ms(pts: int, time_base: str) -> int | None:
    """Convert a PTS in ``time_base`` ("1/90000") to integer ms, half-up, using exact fractions"""
    base = parse_rational(time_base)
    if base is None:
        return None
    return math.floor(Fraction(pts) * base * 1000 + Fraction(1, 2))


def parse_rational(text: Any) -> Fraction | None:
    """Parse an ffprobe rational string (e.g., ``"30000/1001"``) into a ``Fraction``.
    Returns ``None`` for non-strings, malformed fractions, or zero denominators
    (such as ``"0/0"``, which ffprobe outputs when a rate is unknown).
    """
    if not isinstance(text, str) or "/" not in text:
        return None
    num, _, den = text.partition("/")
    try:
        n, d = int(num), int(den)
    except ValueError:
        return None
    return Fraction(n, d) if d != 0 else None


def _to_int(value: Any) -> int | None:
    """Safely coerce a value (often a numeric string in ffprobe JSON) to ``int``"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _rotation(stream: dict[str, Any]) -> int:
    """Extract clockwise display rotation in degrees, normalized to ``[0, 359]``.
    Checks modern ``side_data_list`` (Display Matrix) entries first, then falls
    back to legacy stream ``tags.rotate``. Defaults to ``0`` if unrotated.
    """
    # Modern containers store orientation in side_data_list rather than stream tags
    for side in stream.get("side_data_list", []) or []:
        if "rotation" in side:
            rot = _to_int(side["rotation"])
            if rot is not None:
                return rot % 360  # Normalize negative angles (e.g., -90 -> 270)

    # Legacy fallback (common in older MP4/MOV files)
    rot = _to_int((stream.get("tags") or {}).get("rotate"))
    return (rot or 0) % 360


# ---- running ffprobe -------------------------------------------------------------------
def build_probe_argv(ffprobe: str, path: Path, container: ContainerClass, cfg: IngestConfig) -> list[str]:
    """Argument list for ffprobe. The demuxer is forced and only the ``file`` protocol allowed."""
    return [
        ffprobe,
        "-v", "error",  # Suppress info logs; emit errors only
        "-hide_banner",  # Omit build configuration banner
        "-protocol_whitelist", "file",  # Block network/pipe protocols
        "-f", FORCED_DEMUXER[container],  # Force expected container demuxer
        "-probesize", str(cfg.probe_size_bytes),  # Max bytes read to detect stream info
        "-analyzeduration", str(cfg.analyze_duration_us),  # Max microseconds analyzed
        "-print_format", "json",  # Structured JSON output
        "-show_format",  # Include container-level metadata
        "-show_streams",  # Include per-track stream metadata
        "-i", f"file:{path.resolve()}",  # Explicit file: scheme avoids flag injection
    ]  # fmt: skip


def run_probe(path: Path, container: ContainerClass, cfg: IngestConfig) -> tuple[dict[str, Any], str]:
    """Execute ``ffprobe`` on ``path`` and return ``(parsed_json, stderr)``.
    ``ffprobe`` can exit 0 while reporting non-fatal header damage on ``stderr``,
    so stderr diagnostics are returned alongside the JSON for caller inspection.
    Args:
        path: Filesystem path to the media file.
        container: Pre-detected container classification used to force the demuxer.
        cfg: Ingest configuration specifying binary path, timeouts, and probe limits.
    Returns:
        A tuple of ``(raw_json_dict, stderr_output)``.
    Raises:
        CorruptMedia: If ffprobe exits non-zero, emits invalid JSON, or omits the
            top-level ``format`` object.
    """
    ffprobe = resolve_tool(cfg.ffprobe_path)
    result = run_tool(build_probe_argv(ffprobe, path, container, cfg), timeout_s=cfg.probe_timeout_s)
    if result.returncode != 0:
        raise CorruptMedia(detail=f"ffprobe exit {result.returncode}: {result.stderr.strip()[:500]}")
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise CorruptMedia(detail="ffprobe produced invalid JSON") from exc
    if not isinstance(data, dict) or not isinstance(data.get("format"), dict):
        raise CorruptMedia(detail="ffprobe output has no format section")
    return data, result.stderr


# ---- parsing ---------------------------------------------------------------------------
def _is_vfr(avg: str, real: str) -> bool:
    """Heuristic check for Variable Frame Rate (VFR) video.
    Compares ``avg_frame_rate`` (total frames / duration) against ``real_frame_rate``
    (lowest base framerate that can represent all timestamps). A divergence above
    1% strongly indicates VFR footage (e.g., screen recordings or mobile video).
    """
    a, r = parse_rational(avg), parse_rational(real)
    if not a or not r:
        return False
    return abs(a - r) / r > Fraction(1, 100)


@dataclass(frozen=True)
class ProbeFacts:
    """Immutable, parsed representation of raw ``ffprobe`` JSON output.
    Represents extracted structural facts before business-rule validation
    converts them into a final ``ProbeReport``.
    """
    format_name: str
    nb_streams: int | None
    duration_ms: int | None
    start_time_ms: int | None
    bit_rate: int | None
    videos: list[VideoStreamInfo]
    audios: list[AudioStreamInfo]
    warnings: list[MediaWarning]


def parse_probe(raw: dict[str, Any]) -> ProbeFacts:
    """Convert raw ``ffprobe`` JSON into :class:`ProbeFacts`.
    This function is completely pure (no subprocess or filesystem access, needs no ffmpeg)
     so stream parsing rules can be unit-tested directly against JSON fixtures.
    Args:
        raw: Parsed JSON dictionary containing at least a ``"format"`` key and
            an optional ``"streams"`` list.
    Returns:
        A :class:`ProbeFacts` instance populated with valid video/audio streams,
        container metadata, and any non-fatal parsing warnings.
    """
    fmt = raw["format"]
    videos: list[VideoStreamInfo] = []
    audios: list[AudioStreamInfo] = []
    warnings: list[MediaWarning] = []

    for stream in raw.get("streams", []) or []:
        kind = stream.get("codec_type")
        index = _to_int(stream.get("index"))
        if index is None:
            continue

        # Common timing and bitrate attributes shared across stream types
        time_base = stream.get("time_base") or ""
        start_pts = _to_int(stream.get("start_pts"))
        start_ms = pts_to_ms(start_pts, time_base) if start_pts is not None else None
        duration_ms = seconds_to_ms(stream.get("duration"))
        bit_rate = _to_int(stream.get("bit_rate"))
        disposition = stream.get("disposition") or {}

        if kind == "video":
            # Embedded album/cover art is tagged as a video stream with attached_pic=1
            if disposition.get("attached_pic"):
                continue  # cover art is not a video stream
            width, height = _to_int(stream.get("width")), _to_int(stream.get("height"))
            if not width or not height or width <= 0 or height <= 0:
                continue

            avg = stream.get("avg_frame_rate") or "0/0"
            real = stream.get("real_frame_rate") or "0/0"
            vfr = _is_vfr(avg, real)

            videos.append(
                VideoStreamInfo(
                    index=index,
                    codec=str(stream.get("codec_name") or "unknown"),
                    width=width,
                    height=height,
                    avg_frame_rate=avg,
                    real_frame_rate=real,
                    time_base=time_base,
                    start_pts=start_pts,
                    start_time_ms=start_ms,
                    duration_ms=duration_ms,
                    bit_rate=bit_rate,
                    pix_fmt=stream.get("pix_fmt"),
                    sample_aspect_ratio=stream.get("sample_aspect_ratio"),
                    rotation=_rotation(stream),
                    is_vfr=vfr,
                )
            )
            if vfr:
                warnings.append(
                    MediaWarning(code="VFR_SUSPECTED", message=f"video stream {index}: frame rates differ")
                )

        elif kind == "audio":
            rate, channels = _to_int(stream.get("sample_rate")), _to_int(stream.get("channels"))
            if not rate or not channels or rate <= 0 or channels <= 0:
                continue

            audios.append(
                AudioStreamInfo(
                    index=index,
                    codec=str(stream.get("codec_name") or "unknown"),
                    sample_rate=rate,
                    channels=channels,
                    time_base=time_base or None,
                    start_pts=start_pts,
                    start_time_ms=start_ms,
                    duration_ms=duration_ms,
                    bit_rate=bit_rate,
                    is_default=bool(disposition.get("default")),
                )
            )
        # Non-A/V streams (subtitles, data, attachments) are intentionally ignored

    # Some containers (e.g., fragmented MP4, WebM) omit top-level duration; fall back to the longest individual stream duration when available
    duration_ms = seconds_to_ms(fmt.get("duration"))
    if duration_ms is None:
        candidates = [v.duration_ms for v in videos if v.duration_ms] + [
            a.duration_ms for a in audios if a.duration_ms
        ]
        if candidates:
            duration_ms = max(candidates)
            warnings.append(
                MediaWarning(code="DURATION_FROM_STREAM", message="container duration missing")
            )

    return ProbeFacts(
        format_name=str(fmt.get("format_name") or ""),
        nb_streams=_to_int(fmt.get("nb_streams")),
        duration_ms=duration_ms,
        start_time_ms=seconds_to_ms(fmt.get("start_time")),
        bit_rate=_to_int(fmt.get("bit_rate")),
        videos=videos,
        audios=audios,
        warnings=warnings,
    )
