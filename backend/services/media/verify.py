"""Verification of generated media. Nothing is published unless these checks pass.
Every failure raises :class:`OutputInvalid`; tool problems (missing ffprobe, timeouts, crashes) keep their
own error types. Checks, in order: the file exists and is a plain non-trivial file, ffprobe (forced demuxer,
``file`` protocol only) describes exactly what was requested, durations and frame counts agree with the
source within tolerance, and FFmpeg can decode the whole file without a single error.
"""
from __future__ import annotations
import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from backend.services.media.config import DeriveConfig, IngestConfig
from backend.services.media.derive_plan import ProxyPlan
from backend.services.media.errors import CorruptMedia, OutputInvalid, ToolTimeout
from backend.services.media.models import AudioStreamInfo, MediaWarning, VideoStreamInfo
from backend.services.media.probe import run_probe_demuxer
from backend.services.media.probe_parse import ProbeFacts, parse_probe, seconds_to_ms
from backend.services.media.proc import resolve_tool, run_tool

_BOX_HEADER = 8
_AUDIO_TAIL_MS = 30_000  # how much of the end of the source is read to find its last audio packet


@dataclass(frozen=True)
class VerifiedAudio:
    size_bytes: int
    sha256: str
    stream: AudioStreamInfo
    sample_format: str | None
    duration_ms: int
    duration_samples: int | None
    ffprobe_version: str | None


@dataclass(frozen=True)
class VerifiedProxy:
    size_bytes: int
    sha256: str
    video: VideoStreamInfo
    audio: AudioStreamInfo | None
    duration_ms: int
    faststart: bool
    ffprobe_version: str | None


def sha256_file(path: Path, chunk: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(chunk):
            digest.update(block)
    return digest.hexdigest()


def check_file(path: Path, *, min_bytes: int, label: str) -> int:
    """The output exists, is a regular file (not a link), and is at least ``min_bytes`` long."""
    try:
        info = path.lstat()
    except FileNotFoundError as exc:
        raise OutputInvalid(detail=f"{label}: output file was not created") from exc
    if not path.is_file() or path.is_symlink():
        raise OutputInvalid(detail=f"{label}: output is not a regular file")
    if info.st_size < min_bytes:
        raise OutputInvalid(
            detail=f"{label}: output is {info.st_size} bytes (minimum {min_bytes})"
        )
    return info.st_size


def duration_within(
    actual_ms: int | None, expected_ms: int | None, cfg: DeriveConfig
) -> bool:
    """``True`` when the durations agree within ``max(tolerance_ms, fraction * expected)``."""
    if actual_ms is None or expected_ms is None:
        return False
    allowed = max(
        cfg.duration_tolerance_ms, round(expected_ms * cfg.duration_tolerance_fraction)
    )
    return abs(actual_ms - expected_ms) <= allowed


def _last_packet_end_ms(
    path: Path, demuxer: str, stream_index: int, ingest_cfg: IngestConfig, *, from_ms: int | None
) -> int | None:
    argv = [
        resolve_tool(ingest_cfg.ffprobe_path), "-v", "error", "-hide_banner",
        "-protocol_whitelist", "file", "-f", demuxer,
        "-select_streams", str(stream_index),
    ]  # fmt: skip
    if from_ms is not None:
        argv += ["-read_intervals", f"{from_ms / 1000:.3f}%"]
    argv += [
        "-show_entries", "packet=pts_time,duration_time",
        "-print_format", "json",
        "-i", f"file:{path.resolve()}",
    ]  # fmt: skip
    result = run_tool(argv, timeout_s=ingest_cfg.probe_timeout_s)
    if result.returncode != 0:
        return None
    try:
        packets = json.loads(result.stdout).get("packets", [])
    except (ValueError, AttributeError):
        return None
    ends = []
    for packet in packets:
        start = seconds_to_ms(packet.get("pts_time"))
        if start is not None:
            ends.append(start + (seconds_to_ms(packet.get("duration_time")) or 0))
    return max(ends, default=None)


def measure_audio_end_ms(
    path: Path, demuxer: str, stream_index: int, *, duration_ms: int, ingest_cfg: IngestConfig
) -> int | None:
    """Source time at which the last packet of an audio stream ends, or ``None`` if it cannot be measured.

    Measured from packets because containers disagree on what a stream's duration means. Only the end of
    the file is read; if no audio is found there, all packets of the stream are read.
    """
    try:
        if duration_ms > _AUDIO_TAIL_MS:
            tail = _last_packet_end_ms(
                path, demuxer, stream_index, ingest_cfg, from_ms=duration_ms - _AUDIO_TAIL_MS
            )
            if tail is not None:
                return tail
        return _last_packet_end_ms(path, demuxer, stream_index, ingest_cfg, from_ms=None)
    except ToolTimeout:
        return None


def check_audio_end(
    source_end_ms: int | None, wav_end_ms: int, cfg: DeriveConfig
) -> MediaWarning | None:
    """Compare where the source audio and ``audio.wav`` end, both on the source timeline."""
    if source_end_ms is None:
        return MediaWarning(
            code="AUDIO_TIMELINE_UNVERIFIED",
            message="the end of the source audio could not be measured",
        )
    difference = wav_end_ms - source_end_ms
    if abs(difference) <= cfg.audio_end_tolerance_ms:
        return None
    return MediaWarning(
        code="AUDIO_TIMELINE_MISMATCH",
        message=f"audio.wav ends {abs(difference)} ms {'after' if difference > 0 else 'before'} the source "
        "audio; timestamps taken from it may be shifted",
    )


def probe_output(
    path: Path, demuxer: str, ingest_cfg: IngestConfig
) -> tuple[dict[str, Any], ProbeFacts]:
    """ffprobe a generated file with the same hardening as intake. Unreadable output is ``OutputInvalid``."""
    try:
        raw, _stderr = run_probe_demuxer(path, demuxer, ingest_cfg)
        return raw, parse_probe(raw)
    except CorruptMedia as exc:
        raise OutputInvalid(
            detail=f"generated file cannot be probed: {exc.detail}"
        ) from exc


def decode_fully(
    path: Path, demuxer: str, ingest_cfg: IngestConfig, timeout_s: float
) -> None:
    """Decode the entire file to nowhere. Any error output or non-zero exit is a failure."""
    ffmpeg = resolve_tool(ingest_cfg.ffmpeg_path)
    argv = [
        ffmpeg, "-nostdin", "-nostats", "-hide_banner", "-v", "error", "-xerror",
        "-protocol_whitelist", "file", "-f", demuxer,
        "-i", f"file:{path.resolve()}",
        "-f", "null", "-",
    ]  # fmt: skip
    result = run_tool(argv, timeout_s=timeout_s)
    if result.returncode != 0 or result.stderr.strip():
        raise OutputInvalid(
            detail=f"full decode failed (exit {result.returncode}): {result.stderr.strip()[:500]}"
        )


def moov_before_mdat(path: Path) -> bool:
    """``True`` if the MP4 index (``moov``) precedes the media data, so playback can start while loading."""
    with path.open("rb") as handle:
        while True:
            header = handle.read(_BOX_HEADER)
            if len(header) < _BOX_HEADER:
                return False
            size = int.from_bytes(header[:4], "big")
            kind = header[4:8]
            if kind == b"moov":
                return True
            if kind == b"mdat":
                return False
            if size == 1:
                size = int.from_bytes(handle.read(8), "big")
                skip = size - 16
            else:
                skip = size - _BOX_HEADER
            if size < _BOX_HEADER or skip < 0:
                return False
            handle.seek(skip, os.SEEK_CUR)


def _stream_dict(raw: dict[str, Any], index: int) -> dict[str, Any]:
    for stream in raw.get("streams") or []:
        if isinstance(stream, dict) and stream.get("index") == index:
            return stream
    return {}


def verify_audio(
    path: Path,
    *,
    expected_duration_ms: int | None,
    alternative_duration_ms: int | None = None,
    ingest_cfg: IngestConfig,
    cfg: DeriveConfig,
    timeout_s: float,
) -> VerifiedAudio:
    """``audio.wav`` must be exactly one mono, 16 kHz, 16-bit PCM stream of the expected length."""
    size = check_file(path, min_bytes=cfg.min_audio_bytes, label="audio.wav")
    raw, facts = probe_output(path, "wav", ingest_cfg)
    if "wav" not in facts.format_name.split(","):
        raise OutputInvalid(detail=f"audio.wav: container is {facts.format_name!r}")
    if facts.videos or len(facts.audios) != 1 or facts.stream_count != 1:
        raise OutputInvalid(detail="audio.wav: expected exactly one audio stream")
    audio = facts.audios[0]
    stream = _stream_dict(raw, audio.index)
    problems = []
    if audio.codec != "pcm_s16le":
        problems.append(f"codec {audio.codec}")
    if audio.sample_rate != cfg.audio_sample_rate:
        problems.append(f"sample rate {audio.sample_rate}")
    if audio.channels != cfg.audio_channels:
        problems.append(f"{audio.channels} channels")
    if stream.get("sample_fmt") not in (None, "s16"):
        problems.append(f"sample format {stream.get('sample_fmt')}")
    if problems:
        raise OutputInvalid(detail="audio.wav: " + ", ".join(problems))
    duration_ms = (
        audio.duration_ms if audio.duration_ms is not None else facts.duration_ms
    )
    if not duration_ms or duration_ms <= 0:
        raise OutputInvalid(detail="audio.wav: no usable duration")
    # Containers disagree on whether a stream's duration includes its start offset
    # (Matroska reports the end time), so either reading is accepted.
    if not (
        duration_within(duration_ms, expected_duration_ms, cfg)
        or duration_within(duration_ms, alternative_duration_ms, cfg)
    ):
        raise OutputInvalid(
            detail=f"audio.wav: duration {duration_ms} ms, expected about {expected_duration_ms} ms"
            + (
                f" or {alternative_duration_ms} ms"
                if alternative_duration_ms is not None
                else ""
            )
        )
    if cfg.verify_full_decode:
        decode_fully(path, "wav", ingest_cfg, timeout_s)
    return VerifiedAudio(
        size_bytes=size,
        sha256=sha256_file(path),
        stream=audio,
        sample_format=stream.get("sample_fmt"),
        duration_ms=duration_ms,
        duration_samples=audio.duration_presentation,
        ffprobe_version=facts.ffprobe_version,
    )


def verify_proxy(
    path: Path,
    *,
    plan: ProxyPlan,
    expected_duration_ms: int | None,
    expected_frames: int | None,
    ingest_cfg: IngestConfig,
    cfg: DeriveConfig,
    timeout_s: float,
) -> VerifiedProxy:
    """``proxy.mp4`` must match the plan: H.264 yuv420p at the planned size, upright, square pixels,
    the same frame count and duration as the source, the planned audio, index first, and decodable."""
    size = check_file(path, min_bytes=cfg.min_proxy_bytes, label="proxy.mp4")
    _raw, facts = probe_output(path, "mov", ingest_cfg)
    if "mov" not in facts.format_name.split(","):
        raise OutputInvalid(detail=f"proxy.mp4: container is {facts.format_name!r}")
    if len(facts.videos) != 1:
        raise OutputInvalid(detail=f"proxy.mp4: {len(facts.videos)} video streams")
    wants_audio = plan.audio_index is not None
    if len(facts.audios) != (1 if wants_audio else 0):
        raise OutputInvalid(
            detail=f"proxy.mp4: {len(facts.audios)} audio streams, expected {int(wants_audio)}"
        )
    if facts.stream_count != len(facts.videos) + len(facts.audios):
        raise OutputInvalid(detail="proxy.mp4: unexpected extra streams")

    video = facts.videos[0]
    problems = []
    if video.codec != "h264":
        problems.append(f"codec {video.codec}")
    if video.pixel_format != "yuv420p":
        problems.append(f"pixel format {video.pixel_format}")
    if (video.width, video.height) != (plan.width, plan.height):
        problems.append(
            f"size {video.width}x{video.height}, planned {plan.width}x{plan.height}"
        )
    if video.rotation != 0:
        problems.append(f"still carries rotation {video.rotation}")
    if video.sample_aspect_ratio not in (None, "1:1"):
        problems.append(f"sample aspect ratio {video.sample_aspect_ratio}")
    if expected_frames is not None and video.nb_frames != expected_frames:
        problems.append(f"{video.nb_frames} frames, source has {expected_frames}")
    if problems:
        raise OutputInvalid(detail="proxy.mp4: " + ", ".join(problems))

    duration_ms = (
        video.duration_ms if video.duration_ms is not None else facts.duration_ms
    )
    if duration_ms is None or not duration_within(
        duration_ms, expected_duration_ms, cfg
    ):
        raise OutputInvalid(
            detail=f"proxy.mp4: video duration {duration_ms} ms, expected about {expected_duration_ms} ms"
        )

    audio = facts.audios[0] if wants_audio else None
    if audio is not None:
        audio_problems = []
        if audio.codec != "aac":
            audio_problems.append(f"audio codec {audio.codec}")
        if audio.channels != plan.audio_channels:
            audio_problems.append(f"audio channels {audio.channels}")
        if audio_problems:
            raise OutputInvalid(detail="proxy.mp4: " + ", ".join(audio_problems))

    faststart = moov_before_mdat(path)
    if not faststart:
        raise OutputInvalid(
            detail="proxy.mp4: index (moov) is after the media data; not streamable"
        )
    if cfg.verify_full_decode:
        decode_fully(path, "mov", ingest_cfg, timeout_s)
    return VerifiedProxy(
        size_bytes=size,
        sha256=sha256_file(path),
        video=video,
        audio=audio,
        duration_ms=duration_ms,
        faststart=faststart,
        ffprobe_version=facts.ffprobe_version,
    )
