"""Pydantic v2 models for media ingestion."""
from __future__ import annotations
from datetime import datetime
from enum import StrEnum
from typing import Annotated
from pydantic import BaseModel, ConfigDict, Field

# Reusable constrained integer type for counts, byte sizes, and zero-based indices.
NonNegInt = Annotated[int, Field(ge=0)]


class _Strict(BaseModel):
    """Base model enforcing immutability and rejecting unknown fields.

    All ingestion models inherit from this class so that:
    - Unexpected keys in parsed JSON or ffprobe output raise validation errors.
    - Model instances cannot be mutated accidentally as they pass through pipeline stages.
    """
    model_config = ConfigDict(extra="forbid", frozen=True)


class ContainerClass(StrEnum):
    """High-level media container families"""
    ISOBMFF = "isobmff"  # MP4 / MOV / M4V
    MATROSKA = "matroska"  # MKV / WebM
    AVI = "avi"


class VideoState(StrEnum):
    """Lifecycle states of a video after ingestion."""
    ORIGINAL_STORED = "ORIGINAL_STORED"  # Raw video file validated and stored


class MediaWarning(_Strict):
    """Warning emitted during file validation or probing."""
    code: str  # Machine-readable code
    message: str  # Human-readable message


class VideoStreamInfo(_Strict):
    """Technical metadata extracted from a single video track via ffprobe."""
    index: NonNegInt
    codec: str
    width: Annotated[int, Field(gt=0)]
    height: Annotated[int, Field(gt=0)]
    avg_frame_rate: str
    real_frame_rate: str
    time_base: str
    start_presentation: int | None = None  # Presentation timestamp of the first frame, in timebase units.
    start_time_ms: int | None = None
    duration_ms: int | None = None
    bit_rate: int | None = None
    pixel_format: str | None = None
    sample_aspect_ratio: str | None = None
    rotation: int = 0
    is_vfr: bool = False


class AudioStreamInfo(_Strict):
    """Technical metadata extracted from a single audio track via ffprobe."""
    index: NonNegInt
    codec: str
    sample_rate: Annotated[int, Field(gt=0)]
    channels: Annotated[int, Field(gt=0)]
    time_base: str | None = None
    start_presentation: int | None = None
    start_time_ms: int | None = None
    duration_ms: int | None = None
    bit_rate: int | None = None
    is_default: bool = False


class ProbeReport(_Strict):
    """Complete technical inspection report produced for an uploaded media file."""
    schema_version: int = 2
    source_id: str
    file_name: str  # sanitized display name only; never used to build a path
    sha256: str
    size_bytes: NonNegInt
    duration_ms: Annotated[int, Field(gt=0)]
    container: str  # ffprobe format_name, e.g. "mov,mp4,m4a,3gp,3g2,mj2"
    container_class: ContainerClass
    container_start_time_ms: int | None = None
    bit_rate: int | None = None
    video_streams: list[VideoStreamInfo]
    audio_streams: list[AudioStreamInfo]
    selected_video_index: int | None = None
    selected_audio_index: int | None = None
    warnings: list[MediaWarning] = Field(default_factory=list)


class VideoRecord(_Strict):
    """Durable per-video state record persisted on disk as ``video.json``."""
    video_id: str
    project_id: str
    state: VideoState
    display_name: str
    size_bytes: NonNegInt
    sha256: str
    container_class: ContainerClass
    original_file: str  # file name inside the video's original/ directory, e.g. "source.mp4"
    created_at: datetime


class UploadResponse(_Strict):
    """API response. Contains no filesystem paths. Combines fields from VideoRecord and ProbeReport."""
    video_id: str
    project_id: str
    state: VideoState
    display_name: str
    size_bytes: int
    sha256: str
    container: str
    duration_ms: int
    video_codec: str
    width: int
    height: int
    audio_codec: str
    audio_sample_rate: int
    audio_channels: int
    warnings: list[MediaWarning]
    created_at: datetime


class ErrorBody(_Strict):
    """Structured error details returned inside an API error."""
    code: str
    category: str
    message: str
    retryable: bool  # True if the client can safely retry the request without changes


class ErrorResponse(_Strict):
    """Top-level API error wrapping an ``ErrorBody``."""
    error: ErrorBody
