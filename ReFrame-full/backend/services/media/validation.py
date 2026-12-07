"""Pure media policy: limits, allowlists and stream requirements.
No I/O and no subprocesses. Takes parsed probe facts plus configuration and either returns a
validated :class:`ProbeReport` or raises a structured error.
"""
from __future__ import annotations
from fractions import Fraction
from backend.services.media.config import IngestConfig
from backend.services.media.errors import (DurationOutOfRange, DurationUnavailable, ExtensionMismatch, MediaLimitExceeded,
                                           MissingAudioStream, MissingVideoStream, ResolutionOutOfRange, UnsupportedCodec,
                                           UnsupportedContainer, UnsupportedSignature, UnsupportedStreamLayout)
from backend.services.media.models import (AudioStreamInfo, ContainerClass, MediaWarning, ProbeReport, VideoStreamInfo)
from backend.services.media.probe import ProbeFacts, parse_rational
from backend.services.media.signatures import (CONTAINER_EXTENSIONS, EXPECTED_FORMAT_TOKEN)


def check_container_allowed(container: ContainerClass, cfg: IngestConfig) -> None:
    """Ensure the magic-byte-detected container class is enabled in ``cfg``.
    Raises:
        UnsupportedContainer: If ``container`` is not in ``cfg.allowed_containers``.
    """
    if container not in cfg.allowed_containers:
        raise UnsupportedContainer(detail=f"{container.value} is not in the allowlist")


def check_extension(container: ContainerClass, extension: str) -> list[MediaWarning]:
    """Cross-check the client's extension against the sniffed container.
    A wrong extension is rejected. A missing one is accepted with a warning. The extension is
    never used to decide the container type.
    """
    if extension == "":
        return [MediaWarning(code="EXTENSION_MISSING", message="no file extension supplied")]
    if extension not in CONTAINER_EXTENSIONS[container]:
        raise ExtensionMismatch(detail=f"{extension} does not match {container.value}")
    return []


def select_audio(audios: list[AudioStreamInfo]) -> AudioStreamInfo:
    """Deterministic choice: the stream flagged default, else the lowest index."""
    defaults = [a for a in audios if a.is_default]
    return min(defaults or audios, key=lambda a: a.index)


def validate_facts(facts: ProbeFacts, *, source_id: str, display_name: str, sha256: str, size_bytes: int,
                   container: ContainerClass, cfg: IngestConfig,) -> ProbeReport:
    """Validate :class:`ProbeFacts` against ingest policy and build a :class:`ProbeReport`.
    Enforces container agreement, stream layout rules, codec allowlists, and
    duration/resolution/frame-rate/bitrate bounds. Non-fatal anomalies (such as
    rotation metadata or A/V start-time skew) are recorded as :class:`MediaWarning`
    entries rather than failing validation.
    Args:
        facts: Unvalidated structural metadata parsed from ``ffprobe`` output.
        source_id: Unique identifier for the ingested media asset.
        display_name: Original or sanitized filename for reporting.
        sha256: Hex-encoded SHA-256 digest of the raw media file.
        size_bytes: Exact byte size of the media file.
        container: Container class identified prior to probing via signature sniffing.
        cfg: Ingest configuration holding allowlists and numeric limits.
    Returns:
        A validated :class:`ProbeReport` with selected stream indices and warnings.
    Raises:
        UnsupportedSignature: If ``ffprobe``'s demuxer format disagrees with ``container``.
        MediaLimitExceeded: If stream count, FPS, or bitrate exceeds configured maxima.
        MissingVideoStream: If no valid video stream is present.
        UnsupportedStreamLayout: If more than one video stream is present.
        MissingAudioStream: If no valid audio stream is present.
        UnsupportedCodec: If the selected video or audio codec is not allowlisted.
        DurationUnavailable: If container duration is missing or non-positive.
        DurationOutOfRange: If duration falls outside ``[min_duration_ms, max_duration_ms]``.
        ResolutionOutOfRange: If video width or height falls outside configured bounds.
    """
    limits = cfg.limits
    warnings = list(facts.warnings)

    # Container reported by ffprobe must agree with the signature we sniffed.
    if EXPECTED_FORMAT_TOKEN[container] not in facts.format_name.split(","):
        raise UnsupportedSignature(detail=f"ffprobe format {facts.format_name!r} != sniffed {container.value}")

    # Guard against pathologically muxed files with excessive track counts
    if facts.nb_streams is not None and facts.nb_streams > limits.max_streams:
        raise MediaLimitExceeded(code="TOO_MANY_STREAMS", detail=f"{facts.nb_streams} streams")

    # Require an unambiguous 1-video + >=1-audio layout
    if not facts.videos:
        raise MissingVideoStream()
    if len(facts.videos) > 1:
        raise UnsupportedStreamLayout(
            code="MULTIPLE_VIDEO_STREAMS", detail=f"{len(facts.videos)} video streams"
        )
    if not facts.audios:
        raise MissingAudioStream()

    video: VideoStreamInfo = facts.videos[0]
    audio = select_audio(facts.audios)
    if len(facts.audios) > 1:
        warnings.append(
            MediaWarning(
                code="MULTIPLE_AUDIO_STREAMS",
                message=f"{len(facts.audios)} audio streams; stream {audio.index} selected",
            )
        )

    # Enforce codec allowlists on the selected tracks
    if video.codec not in cfg.allowed_video_codecs:
        raise UnsupportedCodec(detail=f"video codec {video.codec!r}")
    if audio.codec not in cfg.allowed_audio_codecs:
        raise UnsupportedCodec(detail=f"audio codec {audio.codec!r}")

    # Validate overall duration bounds
    if facts.duration_ms is None or facts.duration_ms <= 0:
        raise DurationUnavailable()
    if not limits.min_duration_ms <= facts.duration_ms <= limits.max_duration_ms:
        raise DurationOutOfRange(detail=f"{facts.duration_ms} ms")

    # Validate video frame dimensions
    if not (limits.min_width <= video.width <= limits.max_width) or not (
        limits.min_height <= video.height <= limits.max_height
    ):
        raise ResolutionOutOfRange(detail=f"{video.width}x{video.height}")

    # Compare frame rate using exact rationals; limit_denominator(1000) cleanly represents fractional broadcast rates (e.g., 29.97 -> 30000/1001).
    fps = parse_rational(video.avg_frame_rate) or parse_rational(video.real_frame_rate)
    if fps is not None and fps > Fraction(limits.max_fps).limit_denominator(1000):
        raise MediaLimitExceeded(code="FRAME_RATE_OUT_OF_RANGE", detail=f"{float(fps):.2f} fps")

    # Enforce the overall container bitrate ceiling when reported
    if facts.bit_rate is not None and facts.bit_rate > limits.max_bit_rate_bps:
        raise MediaLimitExceeded(code="BIT_RATE_OUT_OF_RANGE", detail=f"{facts.bit_rate} bps")

    # Emit non-fatal warnings for downstream transcode/sync awareness
    if video.rotation:
        warnings.append(MediaWarning(code="ROTATED_VIDEO", message=f"rotation {video.rotation} degrees"))

    audio_start = audio.start_time_ms or 0
    video_start = video.start_time_ms or 0
    # A >40 ms start-time delta (~1 frame at 24–25 fps) risks noticeable lip-sync drift
    if abs(audio_start - video_start) > 40:
        warnings.append(
            MediaWarning(
                code="AUDIO_VIDEO_START_OFFSET",
                message=f"audio starts {audio_start - video_start} ms after video",
            )
        )

    return ProbeReport(
        source_id=source_id,
        file_name=display_name,
        sha256=sha256,
        size_bytes=size_bytes,
        duration_ms=facts.duration_ms,
        container=facts.format_name,
        container_class=container,
        container_start_time_ms=facts.start_time_ms,
        bit_rate=facts.bit_rate,
        video_streams=[video],
        audio_streams=facts.audios,
        selected_video_index=video.index,
        selected_audio_index=audio.index,
        warnings=warnings,
    )
