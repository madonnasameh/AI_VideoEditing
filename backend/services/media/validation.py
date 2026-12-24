"""Pure media policy: limits, allowlists and stream requirements.
No I/O and no subprocesses. Takes parsed probe facts plus configuration and either returns a
validated :class:`ProbeReport` or raises a structured error.
"""
from __future__ import annotations
from fractions import Fraction

from pydantic import ValidationError

from backend.services.media.config import IngestConfig
from backend.services.media.errors import (
    CorruptMedia,
    DurationOutOfRange,
    DurationUnavailable,
    ExtensionMismatch,
    MediaLimitExceeded,
    MissingAudioStream,
    MissingVideoStream,
    ResolutionOutOfRange,
    UnsupportedCodec,
    UnsupportedContainer,
    UnsupportedSignature,
    UnsupportedStreamLayout,
)
from backend.services.media.models import (
    AudioSelection,
    AudioSelectionReason,
    AudioStreamInfo,
    ContainerClass,
    IgnoreReason,
    MediaWarning,
    MetadataGaps,
    ProbeReport,
    VideoStreamInfo,
)
from backend.services.media.probe_parse import ProbeFacts, parse_rational
from backend.services.media.signatures import (
    CONTAINER_EXTENSIONS,
    EXPECTED_FORMAT_TOKEN,
)


def check_container_allowed(container: ContainerClass, cfg: IngestConfig) -> None:
    if container not in cfg.allowed_containers:
        raise UnsupportedContainer(detail=f"{container.value} is not in the allowlist")


def check_extension(container: ContainerClass, extension: str) -> list[MediaWarning]:
    """Cross-check the client's extension against the sniffed container.

    A wrong extension is rejected. A missing one is accepted with a warning. The extension is
    never used to decide the container type.
    """
    if extension == "":
        return [
            MediaWarning(code="EXTENSION_MISSING", message="no file extension supplied")
        ]
    if extension not in CONTAINER_EXTENSIONS[container]:
        raise ExtensionMismatch(detail=f"{extension} does not match {container.value}")
    return []


def choose_audio(audios: list[AudioStreamInfo]) -> AudioSelection:
    """Pick the audio stream to use and record why. Deterministic, never a silent 'first stream'.

    1. A single usable stream is the only choice.
    2. Commentary / audio-description tracks are set aside unless nothing else exists.
    3. Among the rest, the stream the container flags as default wins (lowest index if several).
    4. If nothing is flagged, the lowest index is used and the reason says so (ambiguous).
    """
    candidates = sorted(a.index for a in audios)
    primary = [a for a in audios if not a.is_auxiliary] or list(audios)
    considered = sorted(a.index for a in primary)
    if len(audios) == 1:
        return AudioSelection(
            selected_index=audios[0].index,
            reason=AudioSelectionReason.ONLY_AUDIO_STREAM,
            candidate_indices=candidates,
            considered_indices=considered,
        )
    defaults = [a for a in primary if a.is_default]
    if defaults:
        chosen, reason = (
            min(defaults, key=lambda a: a.index),
            AudioSelectionReason.DEFAULT_DISPOSITION,
        )
    else:
        chosen, reason = (
            min(primary, key=lambda a: a.index),
            AudioSelectionReason.LOWEST_INDEX_FALLBACK,
        )
    return AudioSelection(
        selected_index=chosen.index,
        reason=reason,
        candidate_indices=candidates,
        considered_indices=considered,
    )


def select_audio(audios: list[AudioStreamInfo]) -> AudioStreamInfo:
    """The selected stream itself (see :func:`choose_audio` for the rule and the recorded reason)."""
    selection = choose_audio(audios)
    return next(a for a in audios if a.index == selection.selected_index)


AV_START_OFFSET_WARN_MS = 40


def _gap_warnings(label: str, gaps: MetadataGaps) -> list[MediaWarning]:
    """One warning per stream/format whose fields were reported but unusable. Unavailable fields are
    normal for many containers and are only recorded in the report, not warned about."""
    if not gaps.invalid:
        return []
    fields = ", ".join(f"{item.field} ({item.reason})" for item in gaps.invalid)
    return [
        MediaWarning(
            code="INVALID_METADATA",
            message=f"{label}: unusable values ignored: {fields}",
        )
    ]


def validate_facts(
    facts: ProbeFacts,
    *,
    source_id: str,
    display_name: str,
    sha256: str,
    size_bytes: int,
    container: ContainerClass,
    cfg: IngestConfig,
) -> ProbeReport:
    limits = cfg.limits
    warnings = list(facts.warnings)

    # Container reported by ffprobe must agree with the signature we sniffed.
    if EXPECTED_FORMAT_TOKEN[container] not in facts.format_name.split(","):
        raise UnsupportedSignature(
            detail=f"ffprobe format {facts.format_name!r} != sniffed {container.value}"
        )

    stream_total = max(facts.nb_streams or 0, facts.stream_count)
    if stream_total > limits.max_streams:
        raise MediaLimitExceeded(
            code="TOO_MANY_STREAMS", detail=f"{stream_total} streams"
        )

    if not facts.videos:
        unusable = [
            i.index
            for i in facts.ignored
            if i.reason is IgnoreReason.UNUSABLE_VIDEO_PARAMETERS
        ]
        raise MissingVideoStream(
            detail=f"unusable video streams: {unusable}" if unusable else None
        )
    if len(facts.videos) > 1:
        raise UnsupportedStreamLayout(
            code="MULTIPLE_VIDEO_STREAMS", detail=f"{len(facts.videos)} video streams"
        )
    if not facts.audios:
        unusable = [
            i.index
            for i in facts.ignored
            if i.reason is IgnoreReason.UNUSABLE_AUDIO_PARAMETERS
        ]
        raise MissingAudioStream(
            detail=f"unusable audio streams: {unusable}" if unusable else None
        )

    video: VideoStreamInfo = facts.videos[0]
    selection = choose_audio(facts.audios)
    audio = next(a for a in facts.audios if a.index == selection.selected_index)
    if len(facts.audios) > 1:
        warnings.append(
            MediaWarning(
                code="MULTIPLE_AUDIO_STREAMS",
                message=f"{len(facts.audios)} audio streams; stream {audio.index} selected "
                f"({selection.reason.value})",
            )
        )
        if selection.reason is AudioSelectionReason.LOWEST_INDEX_FALLBACK:
            warnings.append(
                MediaWarning(
                    code="AUDIO_SELECTION_AMBIGUOUS",
                    message="no audio stream is flagged default; the lowest index was chosen",
                )
            )

    if video.codec not in cfg.allowed_video_codecs:
        raise UnsupportedCodec(detail=f"video codec {video.codec!r}")
    if audio.codec not in cfg.allowed_audio_codecs:
        raise UnsupportedCodec(detail=f"audio codec {audio.codec!r}")

    if facts.duration_ms is None or facts.duration_ms <= 0:
        raise DurationUnavailable()
    if not limits.min_duration_ms <= facts.duration_ms <= limits.max_duration_ms:
        raise DurationOutOfRange(detail=f"{facts.duration_ms} ms")

    if not (limits.min_width <= video.width <= limits.max_width) or not (
        limits.min_height <= video.height <= limits.max_height
    ):
        raise ResolutionOutOfRange(detail=f"{video.width}x{video.height}")

    fps = parse_rational(video.avg_frame_rate) or parse_rational(video.real_frame_rate)
    if fps is not None and fps > Fraction(limits.max_fps).limit_denominator(1000):
        raise MediaLimitExceeded(
            code="FRAME_RATE_OUT_OF_RANGE", detail=f"{float(fps):.2f} fps"
        )

    if facts.bit_rate is not None and facts.bit_rate > limits.max_bit_rate_bps:
        raise MediaLimitExceeded(
            code="BIT_RATE_OUT_OF_RANGE", detail=f"{facts.bit_rate} bps"
        )

    if video.is_vfr:
        warnings.append(
            MediaWarning(
                code="VFR_SUSPECTED",
                message=f"video stream {video.index}: variable frame rate ({video.vfr_basis.value})",
            )
        )
    if video.rotation:
        warnings.append(
            MediaWarning(
                code="ROTATED_VIDEO", message=f"rotation {video.rotation} degrees"
            )
        )
    if audio.start_time_ms is not None and video.start_time_ms is not None:
        offset = audio.start_time_ms - video.start_time_ms
        if abs(offset) > AV_START_OFFSET_WARN_MS:
            warnings.append(
                MediaWarning(
                    code="AUDIO_VIDEO_START_OFFSET",
                    message=f"audio starts {offset} ms after video",
                )
            )
    dropout_ms = facts.audio_dropouts_ms.get(audio.index, 0)
    if dropout_ms > cfg.audio_dropout_warn_ms:
        warnings.append(
            MediaWarning(
                code="AUDIO_DROPOUT",
                message=f"audio stream {audio.index}: about {dropout_ms} ms of audio is missing in one "
                "place; the derived files are silent there",
            )
        )
    if facts.size_bytes is not None and facts.size_bytes != size_bytes:
        warnings.append(
            MediaWarning(
                code="FILE_SIZE_MISMATCH",
                message="size reported by ffprobe differs from the bytes received",
            )
        )
    for ignored in facts.ignored:
        if ignored.reason in (
            IgnoreReason.UNUSABLE_VIDEO_PARAMETERS,
            IgnoreReason.UNUSABLE_AUDIO_PARAMETERS,
        ):
            warnings.append(
                MediaWarning(
                    code="STREAM_IGNORED",
                    message=f"stream {ignored.index} ignored: {ignored.reason.value}",
                )
            )
    warnings += _gap_warnings("format", facts.format_gaps)
    warnings += _gap_warnings(f"video stream {video.index}", video.gaps)
    warnings += _gap_warnings(f"audio stream {audio.index}", audio.gaps)

    try:
        return ProbeReport(
            source_id=source_id,
            file_name=display_name,
            sha256=sha256,
            size_bytes=size_bytes,
            format_size_bytes=facts.size_bytes,
            duration_ms=facts.duration_ms,
            container=facts.format_name,
            container_class=container,
            container_start_time_ms=facts.start_time_ms,
            bit_rate=facts.bit_rate,
            format_gaps=facts.format_gaps,
            video_streams=[video],
            audio_streams=facts.audios,
            selected_video_index=video.index,
            selected_audio_index=audio.index,
            audio_selection=selection,
            ignored_streams=facts.ignored,
            ffprobe_version=facts.ffprobe_version,
            warnings=warnings,
        )
    except ValidationError as exc:
        raise CorruptMedia(
            detail=f"probe report rejected: {exc.error_count()} errors"
        ) from exc
