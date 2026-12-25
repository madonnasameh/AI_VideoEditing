"""Derived media generation: ``audio.wav``, ``proxy.mp4``, ``source_map.json`` and ``metadata.json``.
Inputs: a validated original, its ``ProbeReport`` and the stored record. The original is only ever read
(its hash is checked before and its size/mtime after). Outputs are built in a private staging directory
next to the destination:
1. FFmpeg writes each file to ``<name>.tmp`` (argument list, no shell, timeout scaled to the media length);
2. the file is verified with ffprobe and a full decode, then renamed into place inside staging;
3. the source map is built from measured timings and the proxy's frame times are compared with the source;
4. ``metadata.json`` is written last (the completeness marker);
5. staging replaces ``derived/`` (an existing set is moved aside first, and only when ``replace=True``).
Any exception, including ``KeyboardInterrupt`` and task cancellation, removes the staging directory, so a
half-written set is never visible. Audio and proxy are separate FFmpeg runs.
"""
from __future__ import annotations
import contextlib
import os
import shutil
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from backend.services.media.config import DeriveConfig, IngestConfig
from backend.services.media.derive_models import (
    AudioProcessing,
    DerivedAudio,
    DerivedProxy,
    DerivedProxyAudio,
    MediaMetadata,
    ProcessingConfig,
    ProxyProcessing,
    SourceMap,
)
from backend.services.media.derive_plan import (
    ProxyPlan,
    build_audio_argv,
    build_proxy_argv,
    derive_timeouts,
    plan_proxy,
    selected_streams,
)
from backend.services.media.errors import (
    ArtifactInvalid,
    CorruptMedia,
    DerivedMediaExists,
    DeriveFailed,
    InsufficientStorage,
    OutputInvalid,
    SourceModified,
    StorageError,
    ToolFailed,
)
from backend.services.media.models import MediaWarning, ProbeReport
from backend.services.media.probe import is_crash
from backend.services.media.proc import resolve_tool, run_tool
from backend.services.media.signatures import FORCED_DEMUXER
from backend.services.media.store import (
    DERIVED_METADATA_FILE,
    SOURCE_MAP_FILE,
    MediaStore,
    atomic_write_json,
)
from backend.services.media.timing import build_source_map, check_frame_timing, shown_frames
from backend.services.media.verify import (
    VerifiedAudio,
    VerifiedProxy,
    check_audio_end,
    measure_audio_end_ms,
    sha256_file,
    verify_audio,
    verify_proxy,
)

AUDIO_FILE = "audio.wav"
PROXY_FILE = "proxy.mp4"

# Free-space estimate: 2 Mbit/s proxy plus 16 kHz 16-bit mono WAV, plus a reserve.
_PROXY_BYTES_PER_SECOND = 250_000
_WAV_BYTES_PER_SECOND = 32_000
_RESERVE_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True)
class DerivedMediaResult:
    directory: Path
    metadata: MediaMetadata
    source_map: SourceMap


# ---- FFmpeg execution -----------------------------------------------------------------------
def ffmpeg_version(ffmpeg: str) -> str | None:
    """``6.1.1-3ubuntu5`` from ``ffmpeg -version``; ``None`` if it cannot be read."""
    with contextlib.suppress(Exception):
        result = run_tool([ffmpeg, "-version"], timeout_s=30)
        first = result.stdout.decode("utf-8", "replace").splitlines()[0]
        parts = first.split()
        if (
            len(parts) >= 3
            and parts[0] == "ffmpeg"
            and parts[1] == "version"
            and len(parts[2]) <= 64
        ):
            return parts[2] if parts[2].isprintable() else None
    return None


def run_ffmpeg(
    argv: list[str],
    *,
    timeout_s: float,
    what: str,
    strict: bool,
    warnings: list[MediaWarning],
) -> None:
    """Run one FFmpeg command and classify every way it can fail.

    ``ToolNotFound`` and ``ToolTimeout`` come from ``run_tool`` unchanged (the timeout kills the process).
    """
    result = run_tool(argv, timeout_s=timeout_s)
    stderr = result.stderr.strip()
    if is_crash(result.returncode):
        raise ToolFailed(
            detail=f"{what}: ffmpeg crashed (exit {result.returncode}): {stderr[:300]}"
        )
    if result.returncode != 0:
        if "No space left on device" in stderr:
            raise InsufficientStorage(detail=f"{what}: {stderr[:200]}")
        if "Permission denied" in stderr or "No such file or directory" in stderr:
            raise StorageError(detail=f"{what}: {stderr[:300]}")
        if (
            "Invalid data found" in stderr
            or "rror while decoding" in stderr
            or "corrupt" in stderr.lower()
        ):
            raise CorruptMedia(detail=f"{what}: {stderr[:500]}")
        raise DeriveFailed(
            detail=f"{what}: ffmpeg exit {result.returncode}: {stderr[:500]}"
        )
    if (
        stderr
    ):  # exit 0 but errors were reported: damaged source data that FFmpeg skipped
        if strict:
            raise CorruptMedia(detail=f"{what}: ffmpeg reported errors: {stderr[:500]}")
        warnings.append(
            MediaWarning(
                code="DERIVE_DIAGNOSTICS", message=f"{what}: ffmpeg reported errors"
            )
        )


# ---- helpers ---------------------------------------------------------------------------------
def _fingerprint(path: Path) -> tuple[int, int]:
    info = path.stat()
    return info.st_size, info.st_mtime_ns


def _check_source(
    source: Path, report: ProbeReport, cfg: DeriveConfig
) -> tuple[int, int]:
    if not source.is_file() or source.is_symlink():
        raise SourceModified(detail="original is not a regular file")
    fingerprint = _fingerprint(source)
    if fingerprint[0] != report.size_bytes:
        raise SourceModified(
            detail=f"original is {fingerprint[0]} bytes, recorded {report.size_bytes}"
        )
    if cfg.verify_source_hash and sha256_file(source) != report.sha256:
        raise SourceModified(detail="original no longer matches its recorded SHA-256")
    return fingerprint


def _check_space(directory: Path, report: ProbeReport) -> None:
    seconds = report.duration_ms / 1000
    needed = (
        int(seconds * (_PROXY_BYTES_PER_SECOND + _WAV_BYTES_PER_SECOND))
        + _RESERVE_BYTES
    )
    free = shutil.disk_usage(directory).free
    if free < needed:
        raise InsufficientStorage(detail=f"{free} bytes free, about {needed} needed")


def _publish(staging: Path, destination: Path, *, replace: bool) -> None:
    """Move the finished staging directory into place. An existing set is only replaced on request."""
    backup: Path | None = None
    if destination.exists():
        if not replace:
            raise DerivedMediaExists()
        backup = destination.with_name(f"{destination.name}.old-{uuid.uuid4().hex}")
        os.rename(destination, backup)
    try:
        os.rename(staging, destination)
    except BaseException:
        if backup is not None:
            with contextlib.suppress(OSError):
                os.rename(backup, destination)
        raise
    if backup is not None:
        shutil.rmtree(backup, ignore_errors=True)


def _processing(
    plan: ProxyPlan,
    report: ProbeReport,
    cfg: DeriveConfig,
    *,
    ffmpeg_ver: str | None,
    ffprobe_ver: str | None,
) -> ProcessingConfig:
    assert (
        report.audio_selection is not None
    )  # guaranteed by selected_streams for probe-built reports
    return ProcessingConfig(
        ffmpeg_version=ffmpeg_ver,
        ffprobe_version=ffprobe_ver,
        strict_decode=cfg.strict_decode,
        audio=AudioProcessing(
            source_stream_index=report.audio_selection.selected_index,
            selection_reason=report.audio_selection.reason,
        ),
        proxy=ProxyProcessing(
            source_stream_index=plan.video_index,
            source_display_width=plan.display_width,
            source_display_height=plan.display_height,
            rotation_applied=plan.rotation,
            preset=cfg.proxy_preset,
            crf=cfg.proxy_crf,
            max_height=cfg.proxy_max_height,
            video_filter=plan.video_filter,
            keyframe_interval_s=cfg.proxy_keyframe_interval_s,
            audio_source_stream_index=plan.audio_index,
            audio_codec="aac" if plan.audio_index is not None else None,
            audio_channels=plan.audio_channels,
            audio_sample_rate=plan.audio_sample_rate,
            audio_bitrate_bps=cfg.proxy_audio_bitrate_bps
            if plan.audio_index is not None
            else None,
        ),
    )


def _derived_audio(v: VerifiedAudio) -> DerivedAudio:
    return DerivedAudio(
        file_name=AUDIO_FILE,
        size_bytes=v.size_bytes,
        sha256=v.sha256,
        codec=v.stream.codec,
        sample_format=v.sample_format,
        sample_rate=v.stream.sample_rate,
        channels=v.stream.channels,
        duration_ms=v.duration_ms,
        duration_samples=v.duration_samples,
        time_base=v.stream.time_base,
    )


def _derived_proxy(v: VerifiedProxy) -> DerivedProxy:
    audio = None
    if v.audio is not None:
        audio = DerivedProxyAudio(
            stream_index=v.audio.index,
            codec=v.audio.codec,
            sample_rate=v.audio.sample_rate,
            channels=v.audio.channels,
            start_time_ms=v.audio.start_time_ms,
            duration_ms=v.audio.duration_ms,
        )
    return DerivedProxy(
        file_name=PROXY_FILE,
        size_bytes=v.size_bytes,
        sha256=v.sha256,
        video_codec=v.video.codec,
        profile=v.video.profile,
        width=v.video.width,
        height=v.video.height,
        pixel_format=v.video.pixel_format,
        sample_aspect_ratio=v.video.sample_aspect_ratio,
        display_aspect_ratio=v.video.display_aspect_ratio,
        real_frame_rate=v.video.real_frame_rate,
        avg_frame_rate=v.video.avg_frame_rate,
        time_base=v.video.time_base,
        nb_frames=v.video.nb_frames,
        start_presentation=v.video.start_presentation,
        start_time_ms=v.video.start_time_ms,
        duration_ms=v.duration_ms,
        faststart=v.faststart,
        audio=audio,
    )


# ---- main entry points -----------------------------------------------------------------------
def derive_media(
    source_path: Path,
    report: ProbeReport,
    destination: Path,
    *,
    ingest_cfg: IngestConfig,
    derive_cfg: DeriveConfig | None = None,
    replace: bool = False,
) -> DerivedMediaResult:
    """Generate the four derived artifacts for ``source_path`` into ``destination`` (a directory that
    must not exist yet unless ``replace`` is true; its parent must exist).

    Blocking: runs FFmpeg/ffprobe subprocesses. From async code use ``asyncio.to_thread``.
    Raises :class:`IngestError` subclasses; on any failure nothing is left behind and an existing
    ``destination`` is untouched.
    """
    cfg = derive_cfg or DeriveConfig()
    source_video, source_audio = selected_streams(
        report
    )  # MissingVideoStream / MissingAudioStream
    if not destination.parent.is_dir():
        raise StorageError(detail="destination parent does not exist")
    if destination.exists() and not replace:
        raise DerivedMediaExists()

    plan = plan_proxy(report, cfg)
    ffmpeg = resolve_tool(ingest_cfg.ffmpeg_path)
    demuxer = FORCED_DEMUXER[report.container_class]
    audio_timeout, proxy_timeout = derive_timeouts(report.duration_ms, cfg)
    verify_timeout = max(cfg.verify_timeout_floor_s, report.duration_ms / 1000 * 0.25)

    fingerprint = _check_source(source_path, report, cfg)
    _check_space(destination.parent, report)
    version = ffmpeg_version(ffmpeg)

    warnings: list[MediaWarning] = []
    staging = destination.with_name(f"{destination.name}.tmp-{uuid.uuid4().hex}")
    staging.mkdir(mode=0o700)
    try:
        # audio.wav
        audio_tmp = staging / f"{AUDIO_FILE}.tmp"
        run_ffmpeg(
            build_audio_argv(ffmpeg, source_path, demuxer, source_audio.index, audio_tmp, cfg),
            timeout_s=audio_timeout, what="audio extraction", strict=cfg.strict_decode, warnings=warnings,
        )  # fmt: skip
        audio_ok = verify_audio(
            audio_tmp,
            expected_duration_ms=source_audio.duration_ms or report.duration_ms,
            alternative_duration_ms=(
                source_audio.duration_ms - source_audio.start_time_ms
                if source_audio.duration_ms and source_audio.start_time_ms
                else None
            ),
            ingest_cfg=ingest_cfg, cfg=cfg, timeout_s=verify_timeout,
        )  # fmt: skip
        source_end_ms = measure_audio_end_ms(
            source_path, demuxer, source_audio.index, duration_ms=report.duration_ms, ingest_cfg=ingest_cfg
        )
        # The WAV starts at 0, so its offset is the source start (0 if unknown), as in the source map.
        wav_end_ms = audio_ok.duration_ms + (source_audio.start_time_ms or 0)
        end_warning = check_audio_end(source_end_ms, wav_end_ms, cfg)
        if end_warning is not None:
            warnings.append(end_warning)
        os.replace(audio_tmp, staging / AUDIO_FILE)

        # proxy.mp4
        proxy_tmp = staging / f"{PROXY_FILE}.tmp"
        run_ffmpeg(
            build_proxy_argv(ffmpeg, source_path, demuxer, plan, proxy_tmp, cfg),
            timeout_s=proxy_timeout, what="proxy generation", strict=cfg.strict_decode, warnings=warnings,
        )  # fmt: skip
        proxy_ok = verify_proxy(
            proxy_tmp,
            plan=plan,
            expected_duration_ms=source_video.duration_ms or report.duration_ms,
            expected_frames=shown_frames(source_video),
            ingest_cfg=ingest_cfg, cfg=cfg, timeout_s=verify_timeout,
        )  # fmt: skip
        proxy_final = staging / PROXY_FILE
        os.replace(proxy_tmp, proxy_final)

        # timing: offsets are measured; frame times are compared with the source
        offset_ms = (
            source_video.start_time_ms - (proxy_ok.video.start_time_ms or 0)
            if source_video.start_time_ms is not None
            else 0
        )
        frame_timing, unverified = check_frame_timing(
            source_path=source_path, source_container=report.container_class, source_video=source_video,
            proxy_path=proxy_final, proxy_video=proxy_ok.video, offset_ms=offset_ms,
            ingest_cfg=ingest_cfg, cfg=cfg,
        )  # fmt: skip
        if unverified is not None:
            warnings.append(
                MediaWarning(code="FRAME_TIMING_UNVERIFIED", message=unverified)
            )
        elif frame_timing is not None and not frame_timing.preserved:
            raise OutputInvalid(
                detail=f"proxy frame times differ from the source by up to {frame_timing.max_abs_error_ms} ms "
                f"(tolerance {cfg.frame_time_tolerance_ms} ms, frame count equal: {frame_timing.frame_count_equal})"
            )

        source_map = build_source_map(
            report=report, source_video=source_video, source_audio=source_audio, plan=plan,
            audio_name=AUDIO_FILE, audio_duration_ms=audio_ok.duration_ms,
            proxy_name=PROXY_FILE, proxy_video=proxy_ok.video, proxy_duration_ms=proxy_ok.duration_ms,
            proxy_audio=proxy_ok.audio, frame_timing=frame_timing, warnings=list(warnings),
        )  # fmt: skip
        metadata = MediaMetadata(
            source_id=report.source_id,
            created_at=datetime.now(UTC),
            source=report,
            processing=_processing(
                plan,
                report,
                cfg,
                ffmpeg_ver=version,
                ffprobe_ver=proxy_ok.ffprobe_version or audio_ok.ffprobe_version,
            ),
            audio=_derived_audio(audio_ok),
            proxy=_derived_proxy(proxy_ok),
            warnings=list(warnings),
        )

        # The original must not have changed while we worked.
        if _fingerprint(source_path) != fingerprint:
            raise SourceModified(detail="original changed during processing")

        atomic_write_json(staging / SOURCE_MAP_FILE, source_map)
        atomic_write_json(
            staging / DERIVED_METADATA_FILE, metadata
        )  # last: marks the set complete
        _read_back(staging)
        _publish(staging, destination, replace=replace)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return DerivedMediaResult(destination, metadata, source_map)


def _read_back(directory: Path) -> None:
    """The files on disk must parse into the models they were written from."""
    try:
        MediaMetadata.model_validate_json(
            (directory / DERIVED_METADATA_FILE).read_text(encoding="utf-8")
        )
        SourceMap.model_validate_json(
            (directory / SOURCE_MAP_FILE).read_text(encoding="utf-8")
        )
    except (OSError, ValueError) as exc:
        raise ArtifactInvalid(
            detail=f"written artifact failed read-back: {exc}"
        ) from exc


def generate_derived_media(
    store: MediaStore,
    project_id: str,
    video_id: str,
    *,
    ingest_cfg: IngestConfig,
    derive_cfg: DeriveConfig | None = None,
    replace: bool = False,
) -> DerivedMediaResult:
    """Derive media for a stored video: reads its record and probe report from ``store`` (both validated),
    derives from the immutable original, and writes ``<video>/derived/``."""
    record = store.read_record(project_id, video_id)
    report = store.read_metadata(project_id, video_id)
    if record.sha256 != report.sha256 or record.video_id != report.source_id:
        raise ArtifactInvalid(detail="video record and probe report disagree")
    source = store.original_path(project_id, video_id, record.original_file)
    return derive_media(
        source, report, store.derived_dir(project_id, video_id),
        ingest_cfg=ingest_cfg, derive_cfg=derive_cfg, replace=replace,
    )  # fmt: skip
