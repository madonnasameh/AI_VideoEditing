"""Source map construction: how positions in derived files relate to positions in the original.
All offsets are measured (original stream start from the probe report, derived stream start from ffprobe
on the generated file) so no FFmpeg behaviour is assumed. Frame timestamps of the proxy are compared with
the original's packet PTS, using exact fractions, to prove the VFR timeline survived the transcode.
"""
from __future__ import annotations
import math
from fractions import Fraction
from pathlib import Path
from backend.services.media.config import DeriveConfig, IngestConfig
from backend.services.media.derive_models import (
    DerivedStreamTiming,
    FrameTimingCheck,
    OffsetBasis,
    ProxyGeometry,
    SourceMap,
    SourceStreamTiming,
)
from backend.services.media.derive_plan import ProxyPlan
from backend.services.media.models import (
    AudioStreamInfo,
    ContainerClass,
    MediaWarning,
    ProbeReport,
    VideoStreamInfo,
)
from backend.services.media.probe import read_packet_pts
from backend.services.media.probe_parse import REORDER_MARGIN_PACKETS, parse_rational

_MIN_FRAMES_TO_COMPARE = 2


def shown_frames(video: VideoStreamInfo) -> int | None:
    """Frames a player shows, or ``None`` if the container states no frame count.

    An MP4 frame count includes frames that its edit list hides (decision 0015). FFmpeg does not decode those
    into the proxy, so they must not be expected there.
    """
    if video.nb_frames is None:
        return None
    hidden = video.packet_scan.discarded_packets if video.packet_scan is not None else 0
    return video.nb_frames - hidden


def source_video_timing(video: VideoStreamInfo) -> SourceStreamTiming:
    return SourceStreamTiming(
        index=video.index,
        codec_type="video",
        time_base=video.time_base,
        start_presentation=video.start_presentation,
        start_time_ms=video.start_time_ms,
        duration_presentation=video.duration_presentation,
        duration_ms=video.duration_ms,
        real_frame_rate=video.real_frame_rate,
        avg_frame_rate=video.avg_frame_rate,
        nb_frames=video.nb_frames,
        is_vfr=video.is_vfr,
        rotation=video.rotation,
    )


def source_audio_timing(audio: AudioStreamInfo) -> SourceStreamTiming:
    return SourceStreamTiming(
        index=audio.index,
        codec_type="audio",
        time_base=audio.time_base,
        start_presentation=audio.start_presentation,
        start_time_ms=audio.start_time_ms,
        duration_presentation=audio.duration_presentation,
        duration_ms=audio.duration_ms,
    )


def derived_timing(
    *,
    file_name: str,
    stream_index: int,
    source_stream_index: int,
    source_start_ms: int | None,
    derived: VideoStreamInfo | AudioStreamInfo | None,
    derived_duration_ms: int | None,
) -> DerivedStreamTiming:
    """Timing of one derived stream. ``derived=None`` means a WAV, whose timeline starts at exactly 0."""
    derived_start_ms = (
        0 if derived is None or derived.start_time_ms is None else derived.start_time_ms
    )
    if source_start_ms is None:
        basis, offset = OffsetBasis.SOURCE_START_UNAVAILABLE, 0
    else:
        basis, offset = OffsetBasis.MEASURED, source_start_ms - derived_start_ms
    return DerivedStreamTiming(
        file_name=file_name,
        stream_index=stream_index,
        source_stream_index=source_stream_index,
        time_base=derived.time_base if derived is not None else None,
        start_presentation=derived.start_presentation if derived is not None else None,
        start_time_ms=derived_start_ms,
        duration_ms=derived_duration_ms,
        source_start_time_ms=source_start_ms,
        offset_ms=offset,
        offset_basis=basis,
    )


def _frame_times_ms(
    pts: list[int], packets_read: int, requested: int, time_base: str | None
) -> list[Fraction] | None:
    base = parse_rational(time_base) if time_base else None
    if base is None or base <= 0:
        return None
    ordered = sorted(pts)
    if packets_read >= requested and len(ordered) > REORDER_MARGIN_PACKETS:
        ordered = ordered[
            :-REORDER_MARGIN_PACKETS
        ]  # B-frame neighbours past the window are missing
    return [Fraction(p) * base * 1000 for p in ordered]


def check_frame_timing(
    *,
    source_path: Path,
    source_container: ContainerClass,
    source_video: VideoStreamInfo,
    proxy_path: Path,
    proxy_video: VideoStreamInfo,
    offset_ms: int,
    ingest_cfg: IngestConfig,
    cfg: DeriveConfig,
) -> tuple[FrameTimingCheck | None, str | None]:
    """Compare the first frames' presentation times: ``source = proxy + offset`` within tolerance.

    Returns ``(check, None)``, or ``(None, reason)`` when there was not enough evidence to compare
    (the caller records the reason as a warning; it never silently reports success).
    """
    requested = ingest_cfg.packet_sample_size
    src_pts, src_read, problem = read_packet_pts(
        source_path, source_container, source_video.index, ingest_cfg
    )
    if src_pts is None:
        return None, f"source frame times unavailable: {problem}"
    prx_pts, prx_read, problem = read_packet_pts(
        proxy_path, ContainerClass.ISOBMFF, proxy_video.index, ingest_cfg
    )
    if prx_pts is None:
        return None, f"proxy frame times unavailable: {problem}"
    src = _frame_times_ms(src_pts, src_read, requested, source_video.time_base)
    prx = _frame_times_ms(prx_pts, prx_read, requested, proxy_video.time_base)
    if src is None or prx is None:
        return None, "frame times cannot be converted: a time base is missing"
    count = min(len(src), len(prx))
    if count < _MIN_FRAMES_TO_COMPARE:
        return None, f"only {count} frame times available to compare"
    worst = max(abs(prx[i] + offset_ms - src[i]) for i in range(count))
    max_error = math.ceil(worst)
    expected_frames = shown_frames(source_video)
    frame_count_equal = (
        proxy_video.nb_frames == expected_frames if expected_frames is not None else None
    )
    return (
        FrameTimingCheck(
            frames_compared=count,
            max_abs_error_ms=max_error,
            tolerance_ms=cfg.frame_time_tolerance_ms,
            frame_count_equal=frame_count_equal,
            preserved=max_error <= cfg.frame_time_tolerance_ms
            and frame_count_equal is not False,
        ),
        None,
    )


def build_source_map(
    *,
    report: ProbeReport,
    source_video: VideoStreamInfo,
    source_audio: AudioStreamInfo,
    plan: ProxyPlan,
    audio_name: str,
    audio_duration_ms: int,
    proxy_name: str,
    proxy_video: VideoStreamInfo,
    proxy_duration_ms: int,
    proxy_audio: AudioStreamInfo | None,
    frame_timing: FrameTimingCheck | None,
    warnings: list[MediaWarning],
) -> SourceMap:
    return SourceMap(
        source_id=report.source_id,
        source_sha256=report.sha256,
        source_duration_ms=report.duration_ms,
        container_start_time_ms=report.container_start_time_ms,
        source_video=source_video_timing(source_video),
        source_audio=source_audio_timing(source_audio),
        audio_wav=derived_timing(
            file_name=audio_name,
            stream_index=0,
            source_stream_index=source_audio.index,
            source_start_ms=source_audio.start_time_ms,
            derived=None,
            derived_duration_ms=audio_duration_ms,
        ),
        proxy_video=derived_timing(
            file_name=proxy_name,
            stream_index=proxy_video.index,
            source_stream_index=source_video.index,
            source_start_ms=source_video.start_time_ms,
            derived=proxy_video,
            derived_duration_ms=proxy_duration_ms,
        ),
        proxy_audio=(
            derived_timing(
                file_name=proxy_name,
                stream_index=proxy_audio.index,
                source_stream_index=source_audio.index,
                source_start_ms=source_audio.start_time_ms,
                derived=proxy_audio,
                derived_duration_ms=proxy_audio.duration_ms,
            )
            if proxy_audio is not None
            else None
        ),
        proxy_geometry=ProxyGeometry(
            source_display_width=plan.display_width,
            source_display_height=plan.display_height,
            width=plan.width,
            height=plan.height,
            rotation_applied=plan.rotation,
            scale_x=plan.scale_x,
            scale_y=plan.scale_y,
        ),
        frame_timing=frame_timing,
        warnings=warnings,
    )
