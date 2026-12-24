"""Pure planning for derived media: proxy geometry and the exact FFmpeg argument lists.
No I/O and no subprocesses. Every command follows the rules inherited from intake:
* argument lists only, never a shell; ``-nostdin``; ``-n`` (never overwrite an existing file);
* ``-protocol_whitelist file`` and a forced demuxer (taken from the sniffed container) before ``-i``;
* ``-i file:<absolute path>`` so a path can never be read as an option or a URL;
* explicit ``-map`` of the selected streams, never "the first audio stream";
* output written to a temporary file in the destination directory (the caller publishes it only after
  verification), with an explicit ``-f`` because the temporary name has no useful extension.
"""
from __future__ import annotations
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from backend.services.media.config import DeriveConfig
from backend.services.media.errors import MissingAudioStream, MissingVideoStream
from backend.services.media.models import (
    AudioStreamInfo,
    ProbeReport,
    VideoStreamInfo,
)
from backend.services.media.probe_parse import parse_rational

AAC_MAX_SAMPLE_RATE = (
    48_000  # proxy audio is capped here; the source rate is kept below it
)


# Places decoded audio by its timestamps: missing time becomes silence and overlaps are trimmed, so one
# offset stays valid for the whole file. Used for the WAV and the proxy's audio. ``async=1`` alone ignores
# errors below 100 ms, which add up over many short dropouts; ``min_hard_comp`` (seconds) lowers that to
# 10 ms. See decision 0013.
AUDIO_TIMELINE_FILTER = "aresample=async=1:min_hard_comp=0.01"


@dataclass(frozen=True)
class ProxyPlan:
    """Everything the proxy encode needs, derived from the probe report."""

    video_index: int
    rotation: int
    display_width: int  # source size as displayed: coded width x SAR, swapped with height at 90/270
    display_height: int
    width: int  # proxy size (even, square pixels, upright)
    height: int
    scale_x: float
    scale_y: float
    video_filter: str
    audio_index: int | None
    audio_channels: int | None
    audio_sample_rate: int | None


def selected_streams(report: ProbeReport) -> tuple[VideoStreamInfo, AudioStreamInfo]:
    """The streams the probe report selected. Raises when the report cannot support derivation."""
    video = next(
        (v for v in report.video_streams if v.index == report.selected_video_index),
        None,
    )
    if video is None:
        raise MissingVideoStream(detail="probe report has no selected video stream")
    audio = next(
        (a for a in report.audio_streams if a.index == report.selected_audio_index),
        None,
    )
    if audio is None:
        raise MissingAudioStream(detail="probe report has no selected audio stream")
    return video, audio


def _even(value: int) -> int:
    return max(2, value - value % 2)


def plan_proxy(report: ProbeReport, cfg: DeriveConfig) -> ProxyPlan:
    """Choose the proxy size and filter chain.

    * Square pixels: a non-1:1 sample aspect ratio is folded into the width.
    * Upright: at 90/270 degrees width and height swap (FFmpeg applies the rotation when it decodes).
    * Never upscaled by the height cap: a source at or below ``proxy_max_height`` keeps its height.
    * Even dimensions (required by yuv420p), nearest even width for the chosen height.
    """
    video, audio = selected_streams(report)
    sar = (
        parse_rational(video.sample_aspect_ratio.replace(":", "/"))
        if video.sample_aspect_ratio
        else None
    )
    sar = sar if sar and sar > 0 else Fraction(1)

    display_w = Fraction(video.width) * sar
    display_h = Fraction(video.height)
    if video.rotation in (90, 270):
        display_w, display_h = display_h, display_w

    target_h = _even(min(round(display_h), cfg.proxy_max_height))
    target_w = max(2, 2 * round(display_w * target_h / display_h / 2))

    video_filter = f"scale={target_w}:{target_h}:flags=bicubic,setsar=1,format=yuv420p"
    keeps_audio = cfg.proxy_include_audio
    return ProxyPlan(
        video_index=video.index,
        rotation=video.rotation,
        display_width=max(1, round(display_w)),
        display_height=max(1, round(display_h)),
        width=target_w,
        height=target_h,
        scale_x=float(Fraction(target_w) / display_w),
        scale_y=float(Fraction(target_h) / display_h),
        video_filter=video_filter,
        audio_index=audio.index if keeps_audio else None,
        audio_channels=min(audio.channels, 2) if keeps_audio else None,
        audio_sample_rate=min(audio.sample_rate, AAC_MAX_SAMPLE_RATE)
        if keeps_audio
        else None,
    )


def _common(ffmpeg: str, demuxer: str, source: Path) -> tuple[list[str], list[str]]:
    head = ["-nostdin", "-nostats", "-hide_banner", "-v", "error", "-xerror", "-n"]
    inp = ["-protocol_whitelist", "file", "-f", demuxer]
    return [ffmpeg, *head], inp


def build_audio_argv(
    ffmpeg: str,
    source: Path,
    demuxer: str,
    audio_index: int,
    output: Path,
    cfg: DeriveConfig,
) -> list[str]:
    """``audio.wav``: the selected stream only, mono, 16 kHz, 16-bit little-endian PCM, with dropouts
    filled by silence so that WAV time follows source time."""
    head, inp = _common(ffmpeg, demuxer, source)
    return [
        *head,
        *inp,
        "-i", f"file:{source.resolve()}",
        "-map", f"0:{audio_index}",
        "-map_metadata", "-1",
        "-map_chapters", "-1",
        "-af", AUDIO_TIMELINE_FILTER,
        "-ac", str(cfg.audio_channels),
        "-ar", str(cfg.audio_sample_rate),
        "-c:a", "pcm_s16le",
        "-f", "wav",
        f"file:{output.resolve()}",
    ]  # fmt: skip


def build_proxy_argv(
    ffmpeg: str,
    source: Path,
    demuxer: str,
    plan: ProxyPlan,
    output: Path,
    cfg: DeriveConfig,
) -> list[str]:
    """``proxy.mp4``: H.264 yuv420p, upright, square pixels, source frame timestamps kept
    (``-fps_mode passthrough``), regular keyframes, optional AAC audio with dropouts filled by silence,
    ``+faststart`` for browsers."""
    head, inp = _common(ffmpeg, demuxer, source)
    argv = [
        *head,
        *inp,
        # "-autorotate",  # input option WITH a value: bare form swallows "-i" on FFmpeg 6.x
        "-i", f"file:{source.resolve()}",
        "-map", f"0:{plan.video_index}",
    ]  # fmt: skip
    if plan.audio_index is not None:
        argv += ["-map", f"0:{plan.audio_index}"]
    argv += [
        "-map_metadata", "-1",
        "-map_chapters", "-1",
        "-vf", plan.video_filter,
        "-fps_mode", "passthrough",
        "-c:v", "libx264",
        "-preset", cfg.proxy_preset,
        "-crf", str(cfg.proxy_crf),
        "-profile:v", "high",
        "-force_key_frames", f"expr:gte(t,n_forced*{cfg.proxy_keyframe_interval_s:g})",
    ]  # fmt: skip
    if plan.audio_index is not None:
        argv += [
            "-af", AUDIO_TIMELINE_FILTER,
            "-c:a", "aac",
            "-b:a", str(cfg.proxy_audio_bitrate_bps),
            "-ac", str(plan.audio_channels),
            "-ar", str(plan.audio_sample_rate),
        ]  # fmt: skip
    argv += ["-movflags", "+faststart", "-f", "mp4", f"file:{output.resolve()}"]
    return argv


def derive_timeouts(duration_ms: int, cfg: DeriveConfig) -> tuple[float, float]:
    """``(audio_timeout_s, proxy_timeout_s)``: scale with media length, floored and capped."""
    seconds = duration_ms / 1000
    audio = min(
        cfg.timeout_cap_s,
        max(cfg.timeout_floor_s, seconds * cfg.audio_timeout_per_media_s),
    )
    proxy = min(
        cfg.timeout_cap_s,
        max(cfg.timeout_floor_s, seconds * cfg.proxy_timeout_per_media_s),
    )
    return audio, proxy
