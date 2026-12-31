"""Renders an edit plan to an MP4 file.

``render`` publishes three files that belong together: the video, ``<name>.time_map.json`` and
``<name>.render_report.json``. The report is written last, so a video without one is incomplete.

If a render fails, the only file left is ``<name>.render_report.json`` with the status ``failed`` and the reason
(decision 0024). The next attempt may replace that file. An interrupted render leaves nothing.

Human approval is not checked here. The caller must have passed the backend's approval gate (decision 0010).
"""

from __future__ import annotations

import contextlib
import json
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
from backend.services.render.errors import (
    EditPlanInvalid,
    OutputExists,
    PlanIssue,
    SourceChangedError,
)
from backend.services.render.ffmpeg import Deadline, FfmpegRun, run_ffmpeg
from backend.services.render.models import EditPlan
from backend.services.render.output_check import VerifiedOutput, verify_output
from backend.services.render.paths import require_safe_output
from backend.services.render.report import FailedRenderReport, RenderReport, failure_from
from backend.services.render.time_map import build_time_map
from backend.services.render.validate import check_against_source

logger = logging.getLogger(__name__)

WORK_PREFIX = ".render-"
"""Start of the name of each temporary folder. Only a killed process leaves one behind."""

_8_BIT_FORMATS = frozenset(
    {"yuv420p", "yuvj420p", "yuv422p", "yuvj422p", "yuv444p", "yuvj444p", "nv12", "gbrp", "gray"}
)


@dataclass(frozen=True, slots=True)
class OutputPaths:
    """The three files of one render."""

    root: Path  # the output folder; the report names the video relative to it
    video: Path
    time_map: Path
    report: Path

    @classmethod
    def beside(cls, video: Path, root: Path) -> OutputPaths:
        """Name the two JSON files after the video."""
        return cls(
            root,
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
    output_root: Path,
    deadline: Deadline | None = None,
) -> RenderReport:
    """Render a plan from the original video. Blocking, and uses every CPU core.

    Args:
        edl: The plan. Check its approval first.
        source_path: The original video, never the proxy. It is only read.
        output_path: The ``.mp4`` to create, in an existing folder.
        config: Render settings.
        probe_report: The Phase 2 probe report of the source.
        output_root: Folder that must contain ``output_path``.
        deadline: Time left for everything. ``config.timeout_cap_s`` from now if ``None``.
    Returns:
        The report, which is also saved beside the video together with the time map.
    Raises:
        ValueError: If ``output_path`` does not end in ``.mp4``.
        FileNotFoundError: If the folder of ``output_path`` does not exist.
        UnsafeOutputPath: If the output is the source, or is outside ``output_root``.
        OutputExists: If one of the three output files exists. The report of a failed render does not count.
        EditPlanInvalid: If the plan does not fit the source.
        SourceChangedError: If the source is not the file that the plan was made for, or changed meanwhile.
        RenderToolFailed: If FFmpeg failed.
        RenderTimeout: If FFmpeg, a check or the whole render took too long.
        RenderOutputInvalid: If the rendered file is not as specified.
        TimeMapMismatch: If its timing differs from the plan.
    """
    deadline = deadline or Deadline(config.timeout_cap_s)
    paths = _output_paths(output_path, source_path, output_root)
    with _failure_saved(edl, paths, config):
        if edl.source_sha256 != probe_report.sha256:
            raise SourceChangedError("the edit plan was made for a different source file")
        check_against_source(edl, probe_report, config.edit_plan)
        before = _file_state(source_path)
        if before[0] != probe_report.size_bytes or sha256_file(source_path) != edl.source_sha256:
            raise SourceChangedError("the source is not the file that the edit plan was made for")
        return _render_verified(edl, source_path, before, paths, config, probe_report, deadline)


def render_from_workspace(
    ws: MediaWorkspace,
    project_id: str,
    edl: EditPlan,
    output_path: Path,
    config: RenderConfig,
    *,
    output_root: Path,
    deadline: Deadline | None = None,
) -> RenderReport:
    """Look up the source that a plan names, verify it, and render (decision 0012).

    Args:
        ws: The Phase 2 workspace.
        project_id: Project that holds the source.
        edl: The plan. Check its approval first.
        output_path: The ``.mp4`` to create, in an existing folder.
        config: Render settings.
        output_root: Folder that must contain ``output_path``.
        deadline: Time left for everything. ``config.timeout_cap_s`` from now if ``None``.
    Returns:
        See :func:`render`.
    Raises:
        VideoNotFound: If the project has no video with the plan's ``source_id``.
        SourceChangedError: If the original or the plan's hash does not match.
        RenderError: See :func:`render`.
    """
    deadline = deadline or Deadline(config.timeout_cap_s)
    report = ws.store.read_metadata(project_id, edl.source_id)
    source = ws.cache.original_path(ws.store.read_record(project_id, edl.source_id))
    paths = _output_paths(output_path, source, output_root)
    with _failure_saved(edl, paths, config):
        _verify_original(ws, project_id, edl)
        check_against_source(edl, report, config.edit_plan)
        return _render_verified(edl, source, _file_state(source), paths, config, report, deadline)


def _verify_original(ws: MediaWorkspace, project_id: str, edl: EditPlan) -> None:
    try:
        ws.verify_original_for_render(project_id, edl.source_id, expected_sha256=edl.source_sha256)
    except SourceModified as exc:
        raise SourceChangedError(str(exc)) from exc


def _output_paths(output_path: Path, source_path: Path, output_root: Path) -> OutputPaths:
    """Find every reason not to write to a path. Nothing may be written before this has passed."""
    safe = require_safe_output(output_path, source_path, output_root)
    if safe.suffix.lower() != ".mp4":
        raise ValueError(f"the output must be an .mp4 file: {safe.name}")
    if not safe.parent.is_dir():
        raise FileNotFoundError(f"no such folder: {safe.parent}")
    paths = OutputPaths.beside(safe, output_root.resolve())
    _require_free(paths)
    return paths


def _render_verified(
    edl: EditPlan,
    source: Path,
    before: tuple[int, int],
    paths: OutputPaths,
    config: RenderConfig,
    probe_report: ProbeReport,
    deadline: Deadline,
) -> RenderReport:
    """Render a source whose content was just checked. ``before`` is its state at that moment."""
    spec = build_render_spec(edl, probe_report, config)
    _check_length(edl, spec, config)
    # In the folder of the output, because a file can only be moved atomically within one disk.
    work = paths.video.parent / f"{WORK_PREFIX}{uuid.uuid4().hex}"
    try:
        work.mkdir()
        partial = OutputPaths.beside(work / "output.mp4", paths.root)
        graph = build_filter_graph(spec, config)
        argv = _write_command(work, graph, source, partial.video, spec, config)
        run, output = _run_and_verify(argv, partial.video, spec, config, deadline)
        if _file_state(source) != before:
            raise SourceChangedError("the source changed during the render")
        name = paths.video.relative_to(paths.root).as_posix()
        report = _build_report(edl, probe_report, spec, config, argv, graph, run, output, name)
        time_map = build_time_map(edl, spec.mapping, output.check, output.sha256)
        atomic_write_json(partial.time_map, time_map)
        atomic_write_json(partial.report, report)
        deadline.limit(0)  # the runner would discard a late result, so do not publish it
        _publish(partial, paths)
    finally:
        _remove_work(work)
    logger.info("rendered plan %s in %d ms: %s", edl.plan_id, run.wall_time_ms, paths.video.name)
    return report


def _check_length(edl: EditPlan, spec: RenderSpec, config: RenderConfig) -> None:
    """Refuse if rounding to frames moves the length too far from what was approved (NFR-2).

    The checks after the render compare the file with the rounded length, so they cannot notice this.
    """
    rounded_ms = spec.mapping.output_duration_ms
    if abs(rounded_ms - edl.planned_duration_ms) > config.length_tolerance_ms:
        message = (
            f"the plan is {edl.planned_duration_ms} ms long, but whole frames at "
            f"{spec.mapping.frame_rate} fps would make it {rounded_ms} ms"
        )
        raise EditPlanInvalid([PlanIssue("LENGTH_NOT_KEPT", message)])


def _write_command(
    work: Path, graph: str, source: Path, output: Path, spec: RenderSpec, config: RenderConfig
) -> list[str]:
    """Write the filter graph file, and return the call that uses it."""
    graph_file = work / "graph.txt"
    graph_file.write_text(graph, encoding="utf-8", newline="\n")
    ffmpeg = resolve_tool(config.ffmpeg_path)
    return build_render_argv(ffmpeg, source, graph_file, output, spec, config)


def _run_and_verify(
    argv: list[str], output: Path, spec: RenderSpec, config: RenderConfig, deadline: Deadline
) -> tuple[FfmpegRun, VerifiedOutput]:
    timeout_s = _timeout_s(spec, config)
    run = run_ffmpeg(
        argv, timeout_s=deadline.limit(timeout_s), stderr_tail_lines=config.stderr_tail_lines
    )
    return run, verify_output(output, spec, config, timeout_s=timeout_s, deadline=deadline)


def _remove_work(work: Path) -> None:
    shutil.rmtree(work, ignore_errors=True)
    if work.exists():
        logger.warning("could not remove the temporary folder %s", work)


@contextlib.contextmanager
def _failure_saved(edl: EditPlan, paths: OutputPaths, config: RenderConfig) -> Iterator[None]:
    """Save the reason if the block fails, then let the error continue. Ctrl+C is not a failure."""
    try:
        yield
    except Exception as exc:
        failed = FailedRenderReport(
            plan_id=edl.plan_id,
            plan_version=edl.version,
            edit_plan_sha256=content_sha256(edl.model_dump(mode="json")),
            source_id=edl.source_id,
            source_sha256=edl.source_sha256,
            ffmpeg_version=tool_version(config.ffmpeg_path),
            settings=config,
            error=failure_from(exc),
        )
        try:
            if _is_free(paths.report):  # another render may have finished here meanwhile
                atomic_write_json(paths.report, failed)
        except OSError:  # must not hide why the render failed
            logger.exception("could not save the report of a failed render: %s", paths.report)
        raise


def _is_free(path: Path) -> bool:
    """Whether a file may be created here. The report of a failed render may be replaced."""
    if path.is_symlink():
        return False
    if not path.exists():
        return True
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and data.get("status") == "failed"


def _require_free(paths: OutputPaths) -> None:
    for path in (paths.video, paths.time_map):
        if path.exists() or path.is_symlink():
            raise OutputExists(f"{path.name} already exists; choose another output path")
    if not _is_free(paths.report):
        raise OutputExists(f"{paths.report.name} already exists; choose another output path")


def _publish(partial: OutputPaths, final: OutputPaths) -> None:
    """Move the finished files into place, or none of them."""
    _require_free(final)
    pairs = list(zip(partial.each(), final.each(), strict=True))
    try:
        for temporary, path in pairs:
            os.replace(temporary, path)
    except BaseException:
        for temporary, path in pairs:
            if not temporary.exists():  # it was moved, even if Ctrl+C came right after
                path.unlink(missing_ok=True)
        raise


def _file_state(path: Path) -> tuple[int, int]:
    """Size and modification time. Cheap to compare again after a long render."""
    if not path.is_file():
        raise SourceChangedError(f"the source is missing: {path.name}")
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
    output_file: str,
) -> RenderReport:
    return RenderReport(
        output_file=output_file,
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
