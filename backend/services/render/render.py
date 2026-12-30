"""Renders an edit plan to an MP4 file.

``render`` publishes three files that belong together: the video, ``<name>.time_map.json`` and
``<name>.render_report.json``. The report is written last, so a video without one is incomplete. If anything
fails, none of them is left behind.

Human approval is not checked here. The caller must have passed the backend's approval gate (decision 0010).
"""

from __future__ import annotations

import logging
import os
import shutil
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from backend.core.cache import content_sha256
from backend.services.media.cache_service import tool_version
from backend.services.media.consumer import MediaWorkspace
from backend.services.media.errors import SourceModified
from backend.services.media.models import AudioSelectionReason, ProbeReport
from backend.services.media.proc import resolve_tool
from backend.services.media.store import atomic_write_json
from backend.services.media.verify import sha256_file
from backend.services.render.command import (
    RenderSpec,
    build_filter_graph,
    build_render_argv,
    build_render_spec,
)
from backend.services.render.config import RenderConfig
from backend.services.render.errors import OutputExists
from backend.services.render.ffmpeg import FfmpegRun, run_ffmpeg
from backend.services.render.models import EditPlan
from backend.services.render.output_check import VerifiedOutput, verify_output
from backend.services.render.report import RenderReport
from backend.services.render.time_map import build_time_map
from backend.services.render.validate import check_against_source

logger = logging.getLogger(__name__)

_8_BIT_FORMATS = frozenset(
    {"yuv420p", "yuvj420p", "yuv422p", "yuvj422p", "yuv444p", "yuvj444p", "nv12", "gbrp", "gray"}
)


@dataclass(frozen=True, slots=True)
class OutputPaths:
    """The three files of one render."""

    video: Path
    time_map: Path
    report: Path

    @classmethod
    def beside(cls, video: Path) -> OutputPaths:
        """Name the two JSON files after the video."""
        return cls(
            video,
            video.with_name(f"{video.stem}.time_map.json"),
            video.with_name(f"{video.stem}.render_report.json"),
        )

    def each(self) -> tuple[Path, Path, Path]:
        """In the order in which they are published."""
        return self.video, self.time_map, self.report


def render(
    edl: EditPlan,
    source_path: Path,
    output_path: Path,
    config: RenderConfig,
    *,
    probe_report: ProbeReport,
) -> RenderReport:
    """Render a plan from the original video. Blocking, and uses every CPU core.

    Args:
        edl: The plan. Check its approval first.
        source_path: The original video, never the proxy. It is only read.
        output_path: The ``.mp4`` to create, in an existing folder.
        config: Render settings.
        probe_report: The Phase 2 probe report of the source.
    Returns:
        The report, which is also saved beside the video together with the time map.
    Raises:
        ValueError: If ``output_path`` does not end in ``.mp4``.
        FileNotFoundError: If the folder of ``output_path`` does not exist.
        OutputExists: If one of the three output files exists.
        EditPlanInvalid: If the plan does not fit the source.
        SourceModified: If the source is not the file that the plan was made for, or changed meanwhile.
        RenderToolFailed: If FFmpeg failed.
        RenderTimeout: If FFmpeg or a check took too long.
        RenderOutputInvalid: If the rendered file is not as specified.
        TimeMapMismatch: If its timing differs from the plan.
    """
    paths = _check_request(edl, output_path, config, probe_report)
    before = _file_state(source_path)
    if before[0] != probe_report.size_bytes or sha256_file(source_path) != edl.source_sha256:
        raise SourceModified(detail="the source is not the file that the edit plan was made for")
    return _render_verified(edl, source_path, before, paths, config, probe_report)


def render_from_workspace(
    ws: MediaWorkspace, project_id: str, edl: EditPlan, output_path: Path, config: RenderConfig
) -> RenderReport:
    """Look up the source that a plan names, verify it, and render (decision 0012).

    Args:
        ws: The Phase 2 workspace.
        project_id: Project that holds the source.
        edl: The plan. Check its approval first.
        output_path: The ``.mp4`` to create, in an existing folder.
        config: Render settings.
    Returns:
        See :func:`render`.
    Raises:
        VideoNotFound: If the project has no video with the plan's ``source_id``.
        SourceModified: If the original or the plan's hash does not match.
        RenderError: See :func:`render`.
    """
    report = ws.store.read_metadata(project_id, edl.source_id)
    source = ws.verify_original_for_render(
        project_id, edl.source_id, expected_sha256=edl.source_sha256
    )
    paths = _check_request(edl, output_path, config, report)
    return _render_verified(edl, source, _file_state(source), paths, config, report)


def _check_request(
    edl: EditPlan, output_path: Path, config: RenderConfig, report: ProbeReport
) -> OutputPaths:
    """Find every cheap reason to refuse before the source is hashed."""
    if output_path.suffix.lower() != ".mp4":
        raise ValueError(f"the output must be an .mp4 file: {output_path.name}")
    if not output_path.parent.is_dir():
        raise FileNotFoundError(f"no such folder: {output_path.parent}")
    paths = OutputPaths.beside(output_path)
    _require_free(paths)
    check_against_source(edl, report, config.edit_plan)
    return paths


def _render_verified(
    edl: EditPlan,
    source: Path,
    before: tuple[int, int],
    paths: OutputPaths,
    config: RenderConfig,
    probe_report: ProbeReport,
) -> RenderReport:
    """Render a source whose content was just checked. ``before`` is its state at that moment."""
    spec = build_render_spec(edl, probe_report, config)
    # In the folder of the output, because a file can only be moved atomically within one disk.
    work = paths.video.parent / f".render-{uuid.uuid4().hex}"
    work.mkdir()
    try:
        partial = OutputPaths.beside(work / "output.mp4")
        graph_file = work / "graph.txt"
        graph = build_filter_graph(spec, config)
        graph_file.write_text(graph, encoding="utf-8", newline="\n")
        ffmpeg = resolve_tool(config.ffmpeg_path)
        argv = build_render_argv(ffmpeg, source, graph_file, partial.video, spec, config)
        timeout_s = _timeout_s(spec, config)
        run = run_ffmpeg(argv, timeout_s=timeout_s, stderr_tail_lines=config.stderr_tail_lines)
        output = verify_output(partial.video, spec, config, timeout_s=timeout_s)
        if _file_state(source) != before:
            raise SourceModified(detail="the source changed during the render")
        report = _build_report(edl, probe_report, spec, config, argv, graph, run, output)
        time_map = build_time_map(edl, spec.mapping, output.check, output.sha256)
        atomic_write_json(partial.time_map, time_map)
        atomic_write_json(partial.report, report)
        _publish(partial, paths)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    logger.info("rendered plan %s in %d ms: %s", edl.plan_id, run.wall_time_ms, paths.video.name)
    return report


def _require_free(paths: OutputPaths) -> None:
    for path in paths.each():
        if path.exists() or path.is_symlink():
            raise OutputExists(f"{path.name} already exists; choose another output path")


def _publish(partial: OutputPaths, final: OutputPaths) -> None:
    """Move the finished files into place, or none of them."""
    _require_free(final)
    moved: list[Path] = []
    try:
        for temporary, path in zip(partial.each(), final.each(), strict=True):
            os.replace(temporary, path)
            moved.append(path)
    except BaseException:
        for path in moved:
            path.unlink(missing_ok=True)
        raise


def _file_state(path: Path) -> tuple[int, int]:
    """Size and modification time. Cheap to compare again after a long render."""
    if not path.is_file():
        raise SourceModified(detail=f"the source is missing: {path.name}")
    info = path.stat()
    return info.st_size, info.st_mtime_ns


def _timeout_s(spec: RenderSpec, config: RenderConfig) -> float:
    """Scale with what has to be decoded (up to the last cut) and encoded."""
    last_ms = max(piece.end_ms for piece in spec.pieces)
    media_s = (max(last_ms, 0) + spec.mapping.output_duration_ms) / 1000
    wanted = max(config.timeout_floor_s, media_s * config.timeout_per_media_s)
    return min(wanted, config.timeout_cap_s)


def _build_report(
    edl: EditPlan,
    probe_report: ProbeReport,
    spec: RenderSpec,
    config: RenderConfig,
    argv: list[str],
    graph: str,
    run: FfmpegRun,
    output: VerifiedOutput,
) -> RenderReport:
    return RenderReport(
        plan_id=edl.plan_id,
        plan_version=edl.version,
        edit_plan_sha256=content_sha256(edl.model_dump(mode="json")),
        source_id=edl.source_id,
        source_sha256=edl.source_sha256,
        source_size_bytes=probe_report.size_bytes,
        probe_report_sha256=content_sha256(probe_report.model_dump(mode="json")),
        output_sha256=output.sha256,
        output_size_bytes=output.size_bytes,
        duration_ms=output.duration_ms,
        duration_error_ms=output.duration_ms - edl.planned_duration_ms,
        video_duration_ms=output.video_duration_ms,
        audio_duration_ms=output.audio_duration_ms,
        frame_rate=spec.mapping.frame_rate,
        width=spec.width,
        height=spec.height,
        decode_ok=True,  # verify_output raises otherwise
        argv=argv,
        filter_graph=graph,
        ffmpeg_version=tool_version(config.ffmpeg_path),
        ffprobe_version=output.ffprobe_version,
        wall_time_ms=run.wall_time_ms,
        settings=config,
        warnings=list(_warnings(probe_report, spec, run)),
    )


def _warnings(report: ProbeReport, spec: RenderSpec, run: FfmpegRun) -> Iterator[str]:
    video = next(v for v in report.video_streams if v.index == spec.video_index)
    if spec.audio_index is None:
        yield "NO_AUDIO: the source has no audio, so the output has none"
    selection = report.audio_selection
    if selection and selection.reason is AudioSelectionReason.LOWEST_INDEX_FALLBACK:
        yield f"AUDIO_STREAM_GUESSED: stream {spec.audio_index} was used, but none is marked as default"
    for warning in report.warnings:
        if warning.code == "AUDIO_DROPOUT":
            yield f"AUDIO_DROPOUT: {warning.message}"
    if video.is_vfr is not False:
        yield f"FRAME_RATE_CONVERTED: the source rate varies; the output is {spec.mapping.frame_rate} fps"
    if video.pixel_format is not None and video.pixel_format not in _8_BIT_FORMATS:
        yield f"COLOR_CONVERTED: {video.pixel_format} was converted to 8 bits; HDR can look washed out"
    if run.stderr_tail:
        yield f"FFMPEG_DIAGNOSTICS: {run.stderr_tail}"
