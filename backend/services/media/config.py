"""Configurable limits and allowlists, kept separate from business logic.
Defaults: 4 GiB maximum size, 1 s to 4 h duration, at most 3840x2160 and 120 fps, 16 streams (I'll keep them keda until we agree on something else).
Containers: MP4/MOV and Matroska/WebM. AVI is recognized but disabled by default.
"""
from __future__ import annotations
import os
from collections.abc import Mapping
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field
from backend.services.media.models import ContainerClass

PosInt = Annotated[int, Field(gt=0)]  # Constrained integer type requiring strictly positive (> 0) values.

# Binary byte unit multipliers (IEC standard)
_GiB = 1024**3
_MiB = 1024**2


class IngestLimits(BaseModel):
    """Numeric upper and lower bounds enforced on uploaded media files and streams."""
    model_config = ConfigDict(frozen=True, extra="forbid")
    max_size_bytes: PosInt = 4 * _GiB
    min_duration_ms: PosInt = 1_000
    max_duration_ms: PosInt = 4 * 3_600_000
    min_width: PosInt = 16
    min_height: PosInt = 16
    max_width: PosInt = 3840
    max_height: PosInt = 2160
    max_fps: Annotated[float, Field(gt=0)] = 120.0
    max_streams: PosInt = 16
    max_bit_rate_bps: PosInt = 200_000_000


class IngestConfig(BaseModel):
    """Top-level configuration controlling validation policy, CLI tools, and upload storage."""
    model_config = ConfigDict(frozen=True, extra="forbid")
    limits: IngestLimits = Field(default_factory=IngestLimits)

    # Permitted container families (AVI is recognized during sniffing but blocked by default).
    allowed_containers: frozenset[ContainerClass] = frozenset(
        {ContainerClass.ISOBMFF, ContainerClass.MATROSKA}
    )
    allowed_video_codecs: frozenset[str] = frozenset({"h264", "hevc", "vp9", "av1"})
    allowed_audio_codecs: frozenset[str] = frozenset(
        {"aac", "mp3", "opus", "vorbis", "flac", "ac3", "pcm_s16le", "pcm_s24le", "pcm_s32le", "pcm_f32le"}
    )

    # External FFmpeg / FFprobe binary configuration and probing bounds.
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    probe_timeout_s: Annotated[float, Field(gt=0)] = 60.0
    probe_size_bytes: PosInt = 20_000_000
    analyze_duration_us: PosInt = 10_000_000

    # Packet-timestamp sample used as VFR evidence (first N packets of each video stream).
    packet_sample_enabled: bool = True
    packet_sample_size: Annotated[int, Field(ge=32, le=5_000)] = 256

    # Full packet scan (decision 0014): keyframes, true stream ends, VFR and dropouts over the whole file.
    packet_scan_enabled: bool = True
    packet_scan_timeout_s: Annotated[float, Field(gt=0)] = 600.0
    max_stored_keyframes: Annotated[int, Field(ge=0)] = 20_000  # above this only their number is stored
    # A warning when this much audio is missing in one place. Above the 400 ms Opus may pause in silence.
    audio_dropout_warn_ms: Annotated[int, Field(ge=0)] = 500

    # Cheap early decode checks (head and tail). A full-file decode happens later, during derived-media generation.
    decode_check_enabled: bool = True
    decode_check_seconds: PosInt = 10
    decode_check_timeout_s: Annotated[float, Field(gt=0)] = 60.0

    # Upload handling.
    multipart_overhead_bytes: PosInt = 1 * _MiB
    storage_reserve_bytes: Annotated[int, Field(ge=0)] = 256 * _MiB
    quarantine_max_age_s: PosInt = 3_600


X264Preset = Literal[
    "ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow"
]


class DeriveConfig(BaseModel):
    """Settings for derived media generation (audio.wav and proxy.mp4). Recorded in ``metadata.json``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # audio.wav: speech-recognition input. Fixed by the project brief; fields exist so they are recorded.
    audio_sample_rate: Literal[16000] = 16000
    audio_channels: Literal[1] = 1

    # proxy.mp4: H.264 + AAC, upright, square pixels, faststart. Height is capped, never upscaled.
    proxy_max_height: Annotated[int, Field(ge=144, le=2160)] = 720
    proxy_crf: Annotated[int, Field(ge=0, le=51)] = 23
    proxy_preset: X264Preset = "veryfast"
    proxy_keyframe_interval_s: Annotated[float, Field(gt=0, le=30)] = 2.0
    proxy_include_audio: bool = True
    proxy_audio_bitrate_bps: Annotated[int, Field(ge=32_000, le=320_000)] = 96_000

    # Timeouts scale with media length: max(floor, per_media_s * duration), capped.
    timeout_floor_s: Annotated[float, Field(gt=0)] = 120.0
    audio_timeout_per_media_s: Annotated[float, Field(gt=0)] = 0.25
    proxy_timeout_per_media_s: Annotated[float, Field(gt=0)] = 1.0
    timeout_cap_s: Annotated[float, Field(gt=0)] = 6 * 3600.0
    verify_timeout_floor_s: Annotated[float, Field(gt=0)] = 60.0

    # Verification.
    strict_decode: bool = True  # any FFmpeg error on the source fails the run (closes intake limitation L1)
    verify_full_decode: bool = True  # decode every generated file end to end
    verify_source_hash: bool = True  # re-hash the original before deriving
    duration_tolerance_ms: Annotated[int, Field(ge=0)] = 100
    duration_tolerance_fraction: Annotated[float, Field(ge=0, le=0.5)] = 0.01
    frame_time_tolerance_ms: Annotated[int, Field(ge=0)] = 2
    # audio.wav must end where the source audio ends, or the artifacts carry a warning. Absolute on purpose:
    # duration_tolerance_fraction grows with the lecture and once hid a 2 s shift (decision 0013).
    audio_end_tolerance_ms: Annotated[int, Field(ge=0)] = 50
    min_audio_bytes: PosInt = 1_000
    min_proxy_bytes: PosInt = 1_000


# Mapping of environment variable names to integer fields on ``IngestLimits``.
_ENV_INT = {
    "REFRAME_MAX_UPLOAD_BYTES": "max_size_bytes",
    "REFRAME_MIN_DURATION_MS": "min_duration_ms",
    "REFRAME_MAX_DURATION_MS": "max_duration_ms",
    "REFRAME_MAX_WIDTH": "max_width",
    "REFRAME_MAX_HEIGHT": "max_height",
}


def load_config_from_env(env: Mapping[str, str] | None = None) -> IngestConfig:
    """Build an :class:`IngestConfig` from ``REFRAME_*`` environment variables.
    Args:
        env: Optional key-value mapping to read variables from. Defaults to ``os.environ``
            when ``None``, allowing tests to inject custom environments cleanly.
    Returns:
        A validated, immutable :class:`IngestConfig` instance.
    """
    source = os.environ if env is None else env
    limits: dict[str, int] = {}
    for var, field in _ENV_INT.items():
        if var in source:
            limits[field] = int(source[var])
    top: dict[str, object] = {"limits": IngestLimits(**limits)}
    if "REFRAME_FFMPEG" in source:
        top["ffmpeg_path"] = source["REFRAME_FFMPEG"]
    if "REFRAME_FFPROBE" in source:
        top["ffprobe_path"] = source["REFRAME_FFPROBE"]
    return IngestConfig(**top)  # type: ignore[arg-type]
