"""Pydantic v2 models for derived media: the ``media_metadata`` and ``source_map`` artifacts.
Timing convention: application time is integer milliseconds, and the source PTS and time base are
kept beside every millisecond value. Every derived stream carries ``offset_ms`` so that
    source_ms = derived_ms + offset_ms
where ``derived_ms`` is a position on the derived file's own timeline and ``source_ms`` is a position on the
source stream's timeline (the same timeline ``ProbeReport.*.start_time_ms`` is expressed in).
"""
from __future__ import annotations
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from backend.services.media.models import (
    AudioSelectionReason,
    MediaWarning,
    ProbeReport,
    Rational,
)

NonNegInt = Annotated[int, Field(ge=0)]
Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
FileName = Annotated[
    str, Field(pattern=r"^[A-Za-z0-9_.-]{1,64}$")
]  # a bare name, never a path


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# ---- processing configuration actually used ------------------------------------------------
class AudioProcessing(_Strict):
    source_stream_index: NonNegInt
    selection_reason: AudioSelectionReason
    codec: Literal["pcm_s16le"] = "pcm_s16le"
    sample_rate: Literal[16000] = 16000
    channels: Literal[1] = 1


class ProxyProcessing(_Strict):
    source_stream_index: NonNegInt
    source_display_width: Annotated[
        int, Field(gt=0)
    ]  # after SAR and rotation, before scaling
    source_display_height: Annotated[int, Field(gt=0)]
    rotation_applied: Annotated[int, Field(ge=0, le=270, multiple_of=90)]
    video_codec: Literal["libx264"] = "libx264"
    preset: str
    crf: Annotated[int, Field(ge=0, le=51)]
    pixel_format: Literal["yuv420p"] = "yuv420p"
    max_height: Annotated[int, Field(gt=0)]
    video_filter: str  # the exact -vf chain
    frame_timing: Literal["PASSTHROUGH"] = (
        "PASSTHROUGH"  # source frame timestamps are kept, never resampled
    )
    keyframe_interval_s: Annotated[float, Field(gt=0)]
    faststart: bool = True
    audio_source_stream_index: NonNegInt | None = None
    audio_codec: Literal["aac"] | None = None
    audio_channels: Annotated[int, Field(ge=1, le=2)] | None = None
    audio_sample_rate: Annotated[int, Field(gt=0)] | None = None
    audio_bitrate_bps: Annotated[int, Field(gt=0)] | None = None


class ProcessingConfig(_Strict):
    ffmpeg_version: str | None = None
    ffprobe_version: str | None = None
    strict_decode: bool
    audio: AudioProcessing
    proxy: ProxyProcessing


# ---- generated files ------------------------------------------------------------------------
class OutputFile(_Strict):
    file_name: FileName
    size_bytes: Annotated[int, Field(gt=0)]
    sha256: Sha256


class DerivedAudio(OutputFile):
    codec: str
    sample_format: str | None = None
    sample_rate: Annotated[int, Field(gt=0)]
    channels: Annotated[int, Field(gt=0)]
    duration_ms: NonNegInt
    duration_samples: NonNegInt | None = None
    time_base: Rational | None = None


class DerivedProxyAudio(_Strict):
    stream_index: NonNegInt
    codec: str
    sample_rate: Annotated[int, Field(gt=0)]
    channels: Annotated[int, Field(gt=0)]
    start_time_ms: int | None = None
    duration_ms: NonNegInt | None = None


class DerivedProxy(OutputFile):
    video_codec: str
    profile: str | None = None
    width: Annotated[int, Field(gt=0)]
    height: Annotated[int, Field(gt=0)]
    pixel_format: str | None = None
    sample_aspect_ratio: str | None = None
    display_aspect_ratio: str | None = None
    real_frame_rate: Rational | None = None
    avg_frame_rate: Rational | None = None
    time_base: Rational | None = None
    nb_frames: NonNegInt | None = None
    start_presentation: int | None = None
    start_time_ms: int | None = None
    duration_ms: NonNegInt
    faststart: bool
    audio: DerivedProxyAudio | None = None


class MediaMetadata(_Strict):
    """``derived/metadata.json``: original media metadata, the processing used and what was produced.

    Version 2 embeds a version 4 probe report. Version 1 files can still be read.
    """

    schema_version: Literal[1, 2] = 2
    source_id: str
    created_at: datetime
    source: ProbeReport
    processing: ProcessingConfig
    audio: DerivedAudio
    proxy: DerivedProxy
    warnings: list[MediaWarning] = Field(default_factory=list)

    @model_validator(mode="after")
    def _consistent(self) -> MediaMetadata:
        if self.source.source_id != self.source_id:
            raise ValueError("source_id does not match the embedded probe report")
        if (
            self.processing.audio.source_stream_index
            != self.source.selected_audio_index
        ):
            raise ValueError(
                "processing.audio does not use the probe report's selected audio stream"
            )
        if (
            self.processing.proxy.source_stream_index
            != self.source.selected_video_index
        ):
            raise ValueError(
                "processing.proxy does not use the probe report's selected video stream"
            )
        if (self.proxy.audio is None) != (self.processing.proxy.audio_codec is None):
            raise ValueError("proxy audio and processing.proxy audio settings disagree")
        if self.audio.file_name == self.proxy.file_name:
            raise ValueError("audio and proxy must be different files")
        return self


# ---- source map -----------------------------------------------------------------------------
class OffsetBasis(StrEnum):
    MEASURED = (
        "MEASURED"  # source start (ffprobe) minus derived start (ffprobe on the output)
    )
    SOURCE_START_UNAVAILABLE = (
        "SOURCE_START_UNAVAILABLE"  # source start unknown: offset assumed to be 0
    )


class SourceStreamTiming(_Strict):
    """Timing of one original stream, as probed."""

    index: NonNegInt
    codec_type: Literal["video", "audio"]
    time_base: Rational | None = None
    start_presentation: int | None = None
    start_time_ms: int | None = None
    duration_presentation: NonNegInt | None = None
    duration_ms: NonNegInt | None = None
    real_frame_rate: Rational | None = None
    avg_frame_rate: Rational | None = None
    nb_frames: NonNegInt | None = None
    is_vfr: bool | None = None
    rotation: Annotated[int, Field(ge=0, le=270, multiple_of=90)] | None = None


class DerivedStreamTiming(_Strict):
    """Timing of one stream in a derived file and how it relates to the original stream it came from."""

    file_name: FileName
    stream_index: NonNegInt
    source_stream_index: NonNegInt
    time_base: Rational | None = None
    start_presentation: int | None = None
    start_time_ms: int | None = None
    duration_ms: NonNegInt | None = None
    source_start_time_ms: int | None = None
    offset_ms: int  # source_ms = derived_ms + offset_ms
    offset_basis: OffsetBasis

    @model_validator(mode="after")
    def _offset_matches_starts(self) -> DerivedStreamTiming:
        if self.offset_basis is OffsetBasis.MEASURED:
            if self.source_start_time_ms is None or self.start_time_ms is None:
                raise ValueError("a measured offset needs both start times")
            if self.offset_ms != self.source_start_time_ms - self.start_time_ms:
                raise ValueError("offset_ms is not source start minus derived start")
        elif self.offset_ms != 0:
            raise ValueError("an assumed offset must be 0")
        return self


class ProxyGeometry(_Strict):
    source_display_width: Annotated[
        int, Field(gt=0)
    ]  # coded width x SAR, swapped with height at 90/270
    source_display_height: Annotated[int, Field(gt=0)]
    width: Annotated[int, Field(gt=0)]
    height: Annotated[int, Field(gt=0)]
    rotation_applied: Annotated[int, Field(ge=0, le=270, multiple_of=90)]
    scale_x: Annotated[float, Field(gt=0)]  # proxy_x = source_display_x * scale_x
    scale_y: Annotated[float, Field(gt=0)]


class FrameTimingCheck(_Strict):
    """Evidence that the proxy kept the source frame timestamps (first frames, after the offset)."""

    method: Literal["FIRST_PACKET_PTS"] = "FIRST_PACKET_PTS"
    frames_compared: NonNegInt
    max_abs_error_ms: NonNegInt
    tolerance_ms: NonNegInt
    frame_count_equal: bool | None = None  # None when the source frame count is unknown
    preserved: bool


class SourceMap(_Strict):
    """``derived/source_map.json``: how positions in the derived files map back to the original."""

    schema_version: Literal[1] = 1
    source_id: str
    source_sha256: Sha256
    time_unit: Literal["ms"] = "ms"
    mapping_rule: Literal["source_ms = derived_ms + offset_ms"] = (
        "source_ms = derived_ms + offset_ms"
    )
    source_duration_ms: Annotated[int, Field(gt=0)]
    container_start_time_ms: int | None = None
    source_video: SourceStreamTiming
    source_audio: SourceStreamTiming
    audio_wav: DerivedStreamTiming
    proxy_video: DerivedStreamTiming
    proxy_audio: DerivedStreamTiming | None = None
    proxy_geometry: ProxyGeometry
    frame_timing: FrameTimingCheck | None = None
    warnings: list[MediaWarning] = Field(default_factory=list)

    @model_validator(mode="after")
    def _streams_line_up(self) -> SourceMap:
        if (
            self.source_video.codec_type != "video"
            or self.source_audio.codec_type != "audio"
        ):
            raise ValueError("source stream types are wrong")
        if self.audio_wav.source_stream_index != self.source_audio.index:
            raise ValueError(
                "audio_wav is not mapped to the selected source audio stream"
            )
        if self.proxy_video.source_stream_index != self.source_video.index:
            raise ValueError(
                "proxy_video is not mapped to the selected source video stream"
            )
        if (
            self.proxy_audio is not None
            and self.proxy_audio.source_stream_index != self.source_audio.index
        ):
            raise ValueError(
                "proxy_audio is not mapped to the selected source audio stream"
            )
        return self
