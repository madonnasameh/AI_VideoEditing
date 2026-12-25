"""Pydantic v2 models for media ingestion."""
from __future__ import annotations
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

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


# Rational numbers as ffprobe prints them ("1/90000", "30000/1001"). Kept as strings so the exact source
# value survives; the pattern rejects zero denominators and anything that is not digits/digits.
Rational = Annotated[str, Field(pattern=r"^[0-9]{1,12}/[1-9][0-9]{0,11}$")]


class VfrBasis(StrEnum):
    """What evidence backs ``VideoStreamInfo.is_vfr``. A ``False`` proves a constant frame rate only with
    ``PACKET_SCAN_REGULAR``."""
    RATE_MISMATCH = "RATE_MISMATCH"  # container's average and base frame rates disagree by more than 1%
    PACKET_SAMPLE_IRREGULAR = "PACKET_SAMPLE_IRREGULAR"  # sampled packet timestamps are off a regular grid
    PACKET_SAMPLE_REGULAR = "PACKET_SAMPLE_REGULAR"  # regular within the sampled window only
    PACKET_SCAN_IRREGULAR = "PACKET_SCAN_IRREGULAR"  # all packets read; at least one interval is off the grid
    PACKET_SCAN_REGULAR = "PACKET_SCAN_REGULAR"  # all packets read; every interval is regular
    RATE_METADATA_ONLY = "RATE_METADATA_ONLY"  # rates agree, but no packet sample was available
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"  # nothing usable to decide


class DurationSource(StrEnum):
    """Where a stream duration came from. Container tags are writer-supplied and weaker evidence."""
    STREAM = "STREAM"  # ffprobe duration / duration_ts (demuxer-derived)
    CONTAINER_TAG = "CONTAINER_TAG"  # e.g. Matroska ``DURATION`` tag, which is really the end time
    PACKET_SCAN = "PACKET_SCAN"  # measured: end of the last packet minus the stream's start


class AudioSelectionReason(StrEnum):
    ONLY_AUDIO_STREAM = "ONLY_AUDIO_STREAM"
    DEFAULT_DISPOSITION = "DEFAULT_DISPOSITION"  # the container flags this stream as the default
    LOWEST_INDEX_FALLBACK = "LOWEST_INDEX_FALLBACK"  # nothing flagged: lowest index chosen (ambiguous)


class IgnoreReason(StrEnum):
    ATTACHED_PICTURE = "ATTACHED_PICTURE"  # cover art, not a video track
    UNUSABLE_VIDEO_PARAMETERS = "UNUSABLE_VIDEO_PARAMETERS"  # width/height unavailable or invalid
    UNUSABLE_AUDIO_PARAMETERS = "UNUSABLE_AUDIO_PARAMETERS"  # sample rate/channels unavailable or invalid
    NOT_AUDIO_OR_VIDEO = "NOT_AUDIO_OR_VIDEO"  # subtitle, data, attachment, ...


class InvalidField(_Strict):
    """A field ffprobe reported but whose value is unusable (unparseable, negative, out of range)."""
    field: str
    raw: str  # the offending value, truncated to 80 characters
    reason: str


class MetadataGaps(_Strict):
    """Why some fields are empty. ``unavailable``: ffprobe did not report a value (normal for many
    containers). ``invalid``: a value was reported but cannot be trusted. Both leave the field ``None``."""
    unavailable: list[str] = Field(default_factory=list)
    invalid: list[InvalidField] = Field(default_factory=list)


class PacketTimingSample(_Strict):
    """Presentation-timestamp intervals measured on the first packets of a video stream.

    Intervals are in the stream's own ``time_base`` units (not milliseconds). Covers only the sampled
    window at the start of the file; it is evidence, not a full timeline (see the source map task).
    """
    packets_read: NonNegInt
    intervals: NonNegInt
    median_interval_pts: int | None = None
    min_interval_pts: int | None = None
    max_interval_pts: int | None = None
    tolerance_pts: NonNegInt = 0  # deviation from the median still counted as regular
    irregular_intervals: NonNegInt = 0
    trimmed_tail_packets: NonNegInt = 0  # newest packets dropped because of B-frame reordering


class PacketScan(_Strict):
    """Facts measured from every packet of a stream, without decoding. PTS are in ``time_base`` units.

    Packets that the container marks as discarded (AAC priming, or frames that an MP4 edit list hides) are
    counted in ``packets_read`` and ``discarded_packets`` and otherwise ignored.
    """
    packets_read: NonNegInt
    discarded_packets: NonNegInt = 0  # read by players but never shown or heard
    first_pts: int | None = None
    end_pts: int | None = None  # end of the last packet, not its start
    end_time_ms: int | None = None
    max_gap_pts: NonNegInt | None = None  # largest step between the starts of two consecutive packets


class VideoPacketScan(PacketScan):
    is_vfr: bool | None = None  # None: too few packets to decide
    keyframe_count: NonNegInt = 0
    keyframe_pts: list[int] | None = None  # None: more than ``max_stored_keyframes``


class VideoStreamInfo(_Strict):
    """Technical metadata extracted from a single video track via ffprobe.
    ``width``/``height`` are the coded size; ``rotation`` is the counter-clockwise rotation (0/90/180/270)
    to apply for upright display, as ffprobe reports it, so displayed size swaps at 90/270.
    ``display_aspect_ratio`` is as reported for the coded frame (before rotation).
    ``start_presentation`` and ``duration_presentation`` are in ``time_base`` units (ADR 0002).
    """
    index: NonNegInt
    codec: str
    profile: str | None = None
    width: Annotated[int, Field(gt=0)]
    height: Annotated[int, Field(gt=0)]
    pixel_format: str | None = None
    real_frame_rate: Rational | None = None  # ffprobe r_frame_rate: base rate every timestamp is a multiple of
    avg_frame_rate: Rational | None = None
    time_base: Rational | None = None
    start_presentation: int | None = None  # PTS of the first frame, in timebase units
    start_time_ms: int | None = None
    duration_presentation: NonNegInt | None = None
    duration_ms: NonNegInt | None = None
    duration_source: DurationSource | None = None
    nb_frames: NonNegInt | None = None
    bit_rate: NonNegInt | None = None
    sample_aspect_ratio: str | None = None
    display_aspect_ratio: str | None = None
    rotation: Annotated[int, Field(ge=0, le=270, multiple_of=90)] = 0
    is_vfr: bool | None = None  # None: undecidable
    vfr_basis: VfrBasis = VfrBasis.INSUFFICIENT_DATA
    packet_timing: PacketTimingSample | None = None
    packet_scan: VideoPacketScan | None = None  # None: version 3 report, or the scan failed (see warnings)
    gaps: MetadataGaps = Field(default_factory=MetadataGaps)


class AudioStreamInfo(_Strict):
    """Technical metadata extracted from a single audio track via ffprobe."""
    index: NonNegInt
    codec: str
    profile: str | None = None
    sample_rate: Annotated[int, Field(gt=0)]
    channels: Annotated[int, Field(gt=0)]
    channel_layout: str | None = None
    bit_rate: NonNegInt | None = None
    time_base: Rational | None = None
    start_presentation: int | None = None
    start_time_ms: int | None = None
    duration_presentation: NonNegInt | None = None
    duration_ms: NonNegInt | None = None
    duration_source: DurationSource | None = None
    language: str | None = None
    is_default: bool = False
    is_auxiliary: bool = False  # commentary / audio-description track
    packet_scan: PacketScan | None = None  # None: version 3 report, or the scan failed (see warnings)
    gaps: MetadataGaps = Field(default_factory=MetadataGaps)


class AudioSelection(_Strict):
    """Which audio stream downstream stages should use, and why. Never an implicit 'first stream'."""
    selected_index: NonNegInt
    reason: AudioSelectionReason
    candidate_indices: list[NonNegInt]  # every usable audio stream
    considered_indices: list[NonNegInt]  # candidates after setting auxiliary tracks aside


class IgnoredStream(_Strict):
    """A stream that was seen but not used. Kept so stream indices stay traceable."""
    index: NonNegInt
    codec_type: str | None = None
    codec: str | None = None
    reason: IgnoreReason


class ProbeReport(_Strict):
    """Complete technical inspection report for an uploaded media file (the ``probe_report`` artifact).
    Version 3 adds profile, frame count, aspect ratio, channel layout, per-field gaps, VFR evidence,
    explicit audio selection, ignored streams, and the ffprobe version. Version 4 adds ``packet_scan``
    (decision 0014); version 3 files can still be read. ``duration_ms`` and the other
    ``*_ms`` fields are rounded half-up from the source timing, which is kept beside them.
    """
    schema_version: Literal[3, 4] = 4
    source_id: str
    file_name: str  # sanitized display name only; never used to build a path
    sha256: str
    size_bytes: NonNegInt  # bytes actually received
    format_size_bytes: NonNegInt | None = None  # size ffprobe reports; a mismatch hints at truncation
    duration_ms: Annotated[int, Field(gt=0)]
    container: str  # ffprobe format_name, e.g. "mov,mp4,m4a,3gp,3g2,mj2"
    container_class: ContainerClass
    container_start_time_ms: int | None = None
    bit_rate: NonNegInt | None = None
    format_gaps: MetadataGaps = Field(default_factory=MetadataGaps)
    video_streams: list[VideoStreamInfo]
    audio_streams: list[AudioStreamInfo]
    selected_video_index: int | None = None
    selected_audio_index: int | None = None
    audio_selection: AudioSelection | None = None
    ignored_streams: list[IgnoredStream] = Field(default_factory=list)
    ffprobe_version: str | None = None
    warnings: list[MediaWarning] = Field(default_factory=list)

    @model_validator(mode="after")
    def _selections_refer_to_real_streams(self) -> ProbeReport:
        video_indices = {v.index for v in self.video_streams}
        audio_indices = {a.index for a in self.audio_streams}
        if self.selected_video_index is not None and self.selected_video_index not in video_indices:
            raise ValueError("selected_video_index does not match any video stream")
        if self.selected_audio_index is not None and self.selected_audio_index not in audio_indices:
            raise ValueError("selected_audio_index does not match any audio stream")
        if self.audio_selection is not None:
            if self.audio_selection.selected_index != self.selected_audio_index:
                raise ValueError("audio_selection disagrees with selected_audio_index")
            if set(self.audio_selection.candidate_indices) != audio_indices:
                raise ValueError("audio_selection candidates do not match audio_streams")
        if len(video_indices) != len(self.video_streams) or len(audio_indices) != len(self.audio_streams):
            raise ValueError("duplicate stream index")
        return self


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
