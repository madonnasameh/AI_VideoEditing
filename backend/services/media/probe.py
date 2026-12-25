"""Running ffprobe and turning its output into :class:`ProbeFacts`.

Parsing lives in ``probe_parse`` (pure). This module owns the subprocess side: argument lists,
forced demuxer, ``file`` protocol only, timeouts, and the classification of failures:

* ffprobe missing / not executable     -> ``ToolNotFound``  (503)
* ffprobe exceeds the timeout          -> ``ToolTimeout``   (504, retryable)
* ffprobe killed by a signal           -> ``ToolFailed``    (500)
* the input file cannot be opened      -> ``StorageError``  (500)
* non-zero exit, unusable JSON         -> ``CorruptMedia``  (422)

The names ``seconds_to_ms``, ``pts_to_ms``, ``parse_rational``, ``parse_probe`` and ``ProbeFacts``
are re-exported so existing imports keep working.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from backend.services.media.config import IngestConfig
from backend.services.media.errors import (
    CorruptMedia,
    StorageError,
    ToolFailed,
    ToolTimeout,
)
from backend.services.media.models import (
    ContainerClass,
    MediaWarning,
    PacketTimingSample,
)
from backend.services.media.probe_parse import (
    PacketTally,
    ProbeFacts,
    analyze_packet_pts,
    apply_audio_scan,
    apply_packet_timing,
    apply_video_scan,
    longest_dropout_ms,
    parse_probe,
    parse_rational,
    pts_to_ms,
    seconds_to_ms,
    tally_packet_line,
)
from backend.services.media.proc import resolve_tool, run_tool, run_tool_lines
from backend.services.media.signatures import FORCED_DEMUXER

__all__ = [
    "ProbeFacts",
    "ProbeOutcome",
    "build_packet_sample_argv",
    "build_packet_scan_argv",
    "build_probe_argv",
    "build_probe_argv_for",
    "read_packet_pts",
    "run_probe_demuxer",
    "is_crash",
    "parse_probe",
    "parse_rational",
    "probe_file",
    "pts_to_ms",
    "run_probe",
    "sample_packet_timing",
    "scan_packets",
    "seconds_to_ms",
]

MAX_SAMPLED_VIDEO_STREAMS = 4  # more than one video stream is rejected by policy anyway
# NTSTATUS error codes (access violation, stack overflow, ...). FFmpeg's own errors are negative numbers that
# Windows reports as unsigned, e.g. -22 as 0xFFFFFFEA, so the range needs an upper end too.
_WINDOWS_CRASH_CODES = range(0xC0000000, 0xD0000000)


def is_crash(returncode: int, *, windows: bool | None = None) -> bool:
    """True when the process died abnormally: a negative code on POSIX (killed by a signal), an
    NTSTATUS value such as 0xC0000005 on Windows. Other non-zero codes are ordinary errors
    reported by the tool itself."""
    on_windows = (os.name == "nt") if windows is None else windows
    return returncode < 0 or (on_windows and returncode in _WINDOWS_CRASH_CODES)


def _base_argv(ffprobe: str, demuxer: str, cfg: IngestConfig) -> list[str]:
    """Options shared by every ffprobe call: forced demuxer, ``file`` protocol only, bounded probing."""
    return [
        ffprobe,
        "-v", "error",
        "-hide_banner",
        "-protocol_whitelist", "file",
        "-f", demuxer,
        "-probesize", str(cfg.probe_size_bytes),
        "-analyzeduration", str(cfg.analyze_duration_us),
    ]  # fmt: skip


def build_probe_argv(ffprobe: str, path: Path, container: ContainerClass, cfg: IngestConfig) -> list[str]:
    """Argument list for the main ffprobe call (format, all streams, program version, JSON)."""
    return build_probe_argv_for(ffprobe, path, FORCED_DEMUXER[container], cfg)


def build_probe_argv_for(ffprobe: str, path: Path, demuxer: str, cfg: IngestConfig) -> list[str]:
    """Same call with an explicit demuxer name (``mov``, ``matroska``, ``wav``, ...)."""
    return [
        *_base_argv(ffprobe, demuxer, cfg),
        "-print_format", "json",
        "-show_program_version",
        "-show_format",
        "-show_streams",
        "-i", f"file:{path.resolve()}",
    ]  # fmt: skip


def build_packet_sample_argv(
    ffprobe: str, path: Path, container: ContainerClass, stream_index: int, cfg: IngestConfig
) -> list[str]:
    """Argument list reading only the first N packet timestamps of one stream. No decoding."""
    return [
        *_base_argv(ffprobe, FORCED_DEMUXER[container], cfg),
        "-select_streams", str(stream_index),
        "-read_intervals", f"%+#{cfg.packet_sample_size}",
        "-show_entries", "packet=pts,flags",
        "-print_format", "json",
        "-i", f"file:{path.resolve()}",
    ]  # fmt: skip


def build_packet_scan_argv(
    ffprobe: str, path: Path, container: ContainerClass, cfg: IngestConfig
) -> list[str]:
    """Argument list reading the timestamps of every packet of every stream. No decoding."""
    return [
        *_base_argv(ffprobe, FORCED_DEMUXER[container], cfg),
        "-show_entries", "packet=stream_index,pts,duration,flags",
        "-print_format", "compact=p=0",
        "-i", f"file:{path.resolve()}",
    ]  # fmt: skip


def run_probe(path: Path, container: ContainerClass, cfg: IngestConfig) -> tuple[dict[str, Any], str]:
    """Run ffprobe; return ``(json, stderr)``. See the module docstring for how failures are classified.

    ffprobe can exit 0 while reporting damage on stderr (e.g. an invalid header field), so the
    diagnostics are returned for the caller to weigh.
    """
    return run_probe_demuxer(path, FORCED_DEMUXER[container], cfg)


def run_probe_demuxer(path: Path, demuxer: str, cfg: IngestConfig) -> tuple[dict[str, Any], str]:
    """:func:`run_probe` for any forced demuxer (used to verify generated ``wav`` and ``mov`` files)."""
    ffprobe = resolve_tool(cfg.ffprobe_path)
    result = run_tool(build_probe_argv_for(ffprobe, path, demuxer, cfg), timeout_s=cfg.probe_timeout_s)
    stderr = result.stderr.strip()
    if is_crash(result.returncode):
        raise ToolFailed(detail=f"ffprobe crashed (exit {result.returncode}): {stderr[:300]}")
    if result.returncode != 0:
        if "No such file or directory" in stderr or "Permission denied" in stderr:
            raise StorageError(detail=f"ffprobe could not open the file: {stderr[:300]}")
        raise CorruptMedia(detail=f"ffprobe exit {result.returncode}: {stderr[:500]}")
    try:
        data = json.loads(result.stdout)
    except ValueError as exc:  # JSONDecodeError and UnicodeDecodeError
        raise CorruptMedia(detail="ffprobe produced invalid JSON") from exc
    if not isinstance(data, dict) or not isinstance(data.get("format"), dict):
        raise CorruptMedia(detail="ffprobe output has no format section")
    return data, result.stderr


def read_packet_pts(
    path: Path, container: ContainerClass, stream_index: int, cfg: IngestConfig
) -> tuple[list[int] | None, int, str | None]:
    """First packet PTS (decode order) of one stream, without packets the container marks as discarded.
    Returns ``(pts, packets_read, None)`` or ``(None, 0, reason)``. Never raises for sample-level problems."""
    ffprobe = resolve_tool(cfg.ffprobe_path)
    try:
        result = run_tool(
            build_packet_sample_argv(ffprobe, path, container, stream_index, cfg),
            timeout_s=cfg.probe_timeout_s,
        )
    except ToolTimeout:
        return None, 0, f"packet sample of stream {stream_index} timed out"
    if result.returncode != 0:
        return (
            None,
            0,
            f"packet sample of stream {stream_index} failed (exit {result.returncode})",
        )
    try:
        packets = json.loads(result.stdout).get("packets", [])
    except (ValueError, AttributeError):
        return (
            None,
            0,
            f"packet sample of stream {stream_index} produced unusable output",
        )
    if not isinstance(packets, list):
        return (
            None,
            0,
            f"packet sample of stream {stream_index} produced unusable output",
        )
    pts_values: list[int] = []
    for packet in packets:
        if not isinstance(packet, dict) or "D" in str(packet.get("flags", "")):
            continue
        value = packet.get("pts")
        if isinstance(value, int) and not isinstance(value, bool):
            pts_values.append(value)
    return pts_values, len(packets), None


def sample_packet_timing(
    path: Path, container: ContainerClass, stream_index: int, cfg: IngestConfig
) -> tuple[PacketTimingSample | None, str | None]:
    """Measure packet-timestamp regularity. Never raises for sample-level problems.

    Returns ``(sample, None)`` or ``(None, reason)``; the caller turns a reason into a warning. The
    main probe has already proven ffprobe exists and the file opens, so a failure here only means
    the VFR indication falls back to container metadata.
    """
    pts_values, packets_read, problem = read_packet_pts(
        path, container, stream_index, cfg
    )
    if pts_values is None:
        return None, problem
    return analyze_packet_pts(pts_values, packets_read, cfg.packet_sample_size), None


def scan_packets(
    path: Path, container: ContainerClass, stream_indices: list[int], cfg: IngestConfig
) -> tuple[dict[int, PacketTally] | None, str | None]:
    """Read every packet of the given streams once. Returns ``(tallies, None)`` or ``(None, reason)``.

    Never raises for scan-level problems: like the sample, the scan adds evidence to a file that the main
    probe has already accepted.
    """
    tallies = {index: PacketTally() for index in stream_indices}
    argv = build_packet_scan_argv(resolve_tool(cfg.ffprobe_path), path, container, cfg)
    try:
        result = run_tool_lines(
            argv,
            timeout_s=cfg.packet_scan_timeout_s,
            on_line=lambda line: tally_packet_line(line, tallies),
        )
    except ToolTimeout:
        return None, "packet scan timed out"
    if result.returncode != 0:
        return None, f"packet scan failed (exit {result.returncode})"
    return tallies, None


def _apply_samples(facts: ProbeFacts, path: Path, container: ContainerClass, cfg: IngestConfig) -> ProbeFacts:
    videos = list(facts.videos)
    warnings = list(facts.warnings)
    for position, video in enumerate(videos[:MAX_SAMPLED_VIDEO_STREAMS]):
        sample, problem = sample_packet_timing(path, container, video.index, cfg)
        if problem is not None:
            warnings.append(
                MediaWarning(code="VFR_SAMPLE_UNAVAILABLE", message=problem)
            )
            continue
        videos[position] = apply_packet_timing(video, sample)
    return replace(facts, videos=videos, warnings=warnings)


def _apply_scan(facts: ProbeFacts, path: Path, container: ContainerClass, cfg: IngestConfig) -> ProbeFacts:
    scanned_videos = facts.videos[:MAX_SAMPLED_VIDEO_STREAMS]
    indices = [stream.index for stream in (*scanned_videos, *facts.audios)]
    tallies, problem = scan_packets(path, container, indices, cfg)
    if tallies is None:
        warning = MediaWarning(code="PACKET_SCAN_UNAVAILABLE", message=problem or "packet scan failed")
        return replace(facts, warnings=[*facts.warnings, warning])
    return replace(
        facts,
        videos=[
            apply_video_scan(video, tallies[video.index], cfg.max_stored_keyframes)
            if video.index in tallies
            else video
            for video in facts.videos
        ],
        audios=[apply_audio_scan(audio, tallies[audio.index]) for audio in facts.audios],
        audio_dropouts_ms={
            audio.index: longest_dropout_ms(tallies[audio.index], audio.time_base) for audio in facts.audios
        },
    )


@dataclass(frozen=True)
class ProbeOutcome:
    """Facts plus the raw ffprobe diagnostics (stderr), which the caller weighs."""

    facts: ProbeFacts
    diagnostics: str


def probe_file(
    path: Path, container: ContainerClass, cfg: IngestConfig
) -> ProbeOutcome:
    """Probe one file: main ffprobe run, defensive parsing, a bounded packet sample per video stream,
    then one scan of all packets.

    ``container`` must come from content sniffing (it selects the forced demuxer). Raises the
    errors listed in the module docstring.
    """
    raw, stderr = run_probe(path, container, cfg)
    facts = parse_probe(raw)
    if cfg.packet_sample_enabled:
        facts = _apply_samples(facts, path, container, cfg)
    if cfg.packet_scan_enabled:
        facts = _apply_scan(facts, path, container, cfg)
    return ProbeOutcome(facts, stderr)
