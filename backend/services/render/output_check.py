"""Checks a rendered file against what was asked for. A successful exit code proves nothing about the file."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from backend.services.media.config import IngestConfig
from backend.services.media.errors import OutputInvalid, ToolTimeout
from backend.services.media.models import AudioStreamInfo, ContainerClass, VideoStreamInfo
from backend.services.media.probe import scan_packets
from backend.services.media.probe_parse import PacketTally, ProbeFacts, pts_to_ms
from backend.services.media.verify import (
    check_file,
    decode_fully,
    moov_before_mdat,
    probe_output,
    sha256_file,
)
from backend.services.render.command import RenderSpec
from backend.services.render.config import RenderConfig
from backend.services.render.errors import RenderOutputInvalid, RenderTimeout
from backend.services.render.ffmpeg import Deadline
from backend.services.render.time_map import MeasuredOutput, RenderCheck, check_render

_DEMUXER = "mov"


@dataclass(frozen=True, slots=True)
class VerifiedOutput:
    """Facts measured from a file that passed every check."""

    sha256: str
    size_bytes: int
    duration_ms: int  # of the container
    video_duration_ms: int
    audio_duration_ms: int | None
    check: RenderCheck
    ffprobe_version: str | None


def verify_output(
    path: Path, spec: RenderSpec, cfg: RenderConfig, *, timeout_s: float, deadline: Deadline
) -> VerifiedOutput:
    """Probe, measure and fully decode a rendered file.

    Args:
        path: The temporary output.
        spec: What the file should contain.
        cfg: Render settings.
        timeout_s: Limit for decoding the file.
        deadline: Time left for the whole render.
    Returns:
        Measured facts for the render report and the time map.
    Raises:
        RenderOutputInvalid: If a stream, the length or the content is wrong.
        TimeMapMismatch: If the timing differs from the time map.
        RenderTimeout: If a check took too long.
    """
    try:
        size = check_file(path, min_bytes=cfg.min_output_bytes, label="rendered video")
        _, facts = probe_output(path, _DEMUXER, _tools(cfg, deadline))
        problems = list(_layout_problems(path, facts, spec, cfg))
        if problems:
            raise RenderOutputInvalid(problems)
        measured = _measure(path, facts, _tools(cfg, deadline))
        check = check_render(spec.mapping, measured, cfg.time_map)
        duration_ms = _container_duration_ms(facts, spec, cfg)
        decode_fully(path, _DEMUXER, _tools(cfg, deadline), deadline.limit(timeout_s))
    except OutputInvalid as exc:
        raise RenderOutputInvalid([exc.detail or exc.public_message]) from exc
    except ToolTimeout as exc:
        raise RenderTimeout(f"checking the rendered video: {exc}") from exc
    return VerifiedOutput(
        sha256=sha256_file(path),
        size_bytes=size,
        duration_ms=duration_ms,
        video_duration_ms=facts.videos[0].duration_ms or duration_ms,
        audio_duration_ms=facts.audios[0].duration_ms if facts.audios else None,
        check=check,
        ffprobe_version=facts.ffprobe_version,
    )


def _tools(cfg: RenderConfig, deadline: Deadline) -> IngestConfig:
    """Tool settings for the next check, which gets no more than the time left now."""
    timeout_s = deadline.limit(cfg.probe_timeout_s)
    return IngestConfig(
        ffmpeg_path=cfg.ffmpeg_path,
        ffprobe_path=cfg.ffprobe_path,
        probe_timeout_s=timeout_s,
        packet_scan_timeout_s=timeout_s,
    )


def _layout_problems(
    path: Path, facts: ProbeFacts, spec: RenderSpec, cfg: RenderConfig
) -> Iterator[str]:
    audio_count = 0 if spec.audio_index is None else 1
    if (len(facts.videos), len(facts.audios)) != (1, audio_count):
        found = f"{len(facts.videos)} video and {len(facts.audios)} audio streams"
        yield f"the output has {found}, expected 1 and {audio_count}"
        return
    if facts.stream_count != 1 + audio_count:
        yield "the output has a stream that is neither video nor audio"
    yield from _video_problems(facts.videos[0], spec, cfg)
    if facts.audios:
        yield from _audio_problems(facts.audios[0], spec, cfg)
    if cfg.faststart and not moov_before_mdat(path):
        yield "the index is after the media data, so a browser cannot start early"


def _video_problems(video: VideoStreamInfo, spec: RenderSpec, cfg: RenderConfig) -> Iterator[str]:
    if (video.codec, video.pixel_format) != ("h264", cfg.pixel_format):
        yield f"video is {video.codec} {video.pixel_format}, expected h264 {cfg.pixel_format}"
    if (video.width, video.height) != (spec.width, spec.height):
        yield f"size is {video.width}x{video.height}, expected {spec.width}x{spec.height}"
    if video.rotation != 0:
        yield f"the output still has a rotation of {video.rotation} degrees"
    if video.sample_aspect_ratio not in (None, "1:1"):
        yield f"pixels are not square: {video.sample_aspect_ratio}"


def _audio_problems(audio: AudioStreamInfo, spec: RenderSpec, cfg: RenderConfig) -> Iterator[str]:
    found = (audio.codec, audio.sample_rate, audio.channels)
    expected = (cfg.audio_codec, cfg.audio_sample_rate, spec.audio_channels)
    if found != expected:
        yield f"audio (codec, rate, channels) is {found}, expected {expected}"


def _measure(path: Path, facts: ProbeFacts, tools: IngestConfig) -> MeasuredOutput:
    video = facts.videos[0]
    audio = facts.audios[0] if facts.audios else None
    indices = [video.index] if audio is None else [video.index, audio.index]
    tallies, problem = scan_packets(path, ContainerClass.ISOBMFF, indices, tools)
    if tallies is None or video.time_base is None:
        raise RenderOutputInvalid([problem or "the video stream has no time base"])
    start, end = _audio_ends_ms(tallies[audio.index], audio.time_base) if audio else (None, None)
    if audio and start is None:
        raise RenderOutputInvalid(["the audio stream has no usable packets"])
    return MeasuredOutput(
        frame_pts=sorted(tallies[video.index].pts),
        time_base=Fraction(video.time_base),
        audio_start_ms=start,
        audio_end_ms=end,
    )


def _audio_ends_ms(tally: PacketTally, time_base: str | None) -> tuple[int | None, int | None]:
    if not tally.pts or tally.known_end is None or time_base is None:
        return None, None
    # The packet before 0 holds only encoder priming, which players skip.
    return pts_to_ms(max(0, min(tally.pts)), time_base), pts_to_ms(tally.known_end, time_base)


def _container_duration_ms(facts: ProbeFacts, spec: RenderSpec, cfg: RenderConfig) -> int:
    expected = spec.mapping.output_duration_ms
    found = facts.duration_ms
    if found is None or abs(found - expected) > cfg.time_map.av_tolerance_ms:
        raise RenderOutputInvalid([f"the output lasts {found} ms, expected {expected} ms"])
    return found
