"""The ``render`` stage of the pipeline: renders an approved edit plan into the project's output folder.

Each render has its own folder, ``projects/<project_id>/renders/<name>/``. The name is calculated from everything
that can change the result, so the same render always finds the same folder. A finished render there is used
again if its files are intact, and anything else is cleared first (decision 0026).
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import time
import uuid
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from backend.core.cache import content_sha256
from backend.services.media.cache_lock import FileLock
from backend.services.media.cache_service import tool_version
from backend.services.media.consumer import MediaWorkspace
from backend.services.media.errors import IngestError
from backend.services.media.proc import resolve_tool
from backend.services.media.safety import safe_join
from backend.services.media.verify import sha256_file
from backend.services.render.config import RenderConfig
from backend.services.render.errors import (
    RenderError,
    RenderFilesInUse,
    RenderInProgress,
    RenderSettingsInvalid,
)
from backend.services.render.ffmpeg import Deadline
from backend.services.render.models import EditPlan
from backend.services.render.render import WORK_PREFIX, OutputPaths, render_from_workspace
from backend.services.render.report import RenderReport
from backend.services.render.time_map import TimeMap, load_time_map
from backend.workers.runner import StageContext, register_stage

logger = logging.getLogger(__name__)

STAGE_ID = "render"
STAGE_VERSION = "2"
"""Part of the cache key. Change it when the render code can give a different video or time map."""

RENDERS_DIR = "renders"
"""The output folder of a project."""

CONFIG_KEY = "render"
"""Where the project config holds ``RenderConfig`` fields."""

TOOL_FIELDS = frozenset({"ffmpeg_path", "ffprobe_path"})
NON_CONTENT_FIELDS = TOOL_FIELDS | {
    "timeout_floor_s",
    "timeout_per_media_s",
    "timeout_cap_s",
    "probe_timeout_s",
    "stderr_tail_lines",
}
"""Settings that cannot change the result. All others are in the cache key, so that forgetting one here only
costs an extra render."""

_VIDEO_NAME = "output.mp4"
_LOCK_NAME = ".lock"
_OLD_PREFIX = ".old-"
_NAME_LENGTH = 16  # hex digits; short, because Windows limits the length of a path


def run(ctx: StageContext) -> dict[str, BaseModel]:
    """Render the approved edit plan.

    Args:
        ctx: Holds the ``edit_plan`` input. The runner has already checked its approval (decision 0010).
    Returns:
        The ``render_report`` and ``time_map`` artifacts.
    Raises:
        RenderInProgress: If this project already has a render running.
        RenderError: If the render failed. The reason is also saved in the folder of the render.
    """
    plan = _plan(ctx)
    config = _settings(ctx)
    elapsed_s = time.monotonic() - ctx.started_monotonic
    deadline = Deadline(ctx.stage.timeout_seconds - elapsed_s)
    folder_name = content_sha256(
        {"plan": plan.model_dump(mode="json"), "stage": STAGE_VERSION, **cache_facts(ctx)}
    )[:_NAME_LENGTH]
    with _render_errors_only():
        ws = MediaWorkspace(ctx.data_dir)
        root = _renders_root(ws, ctx.project_id)
        root.mkdir(parents=True, exist_ok=True)
        with _only_render(root):
            _sweep(root)
            paths = OutputPaths.beside(root / folder_name / _VIDEO_NAME, root)
            found = _finished_render(paths)
            if found is not None:
                logger.info("using the finished render in %s", paths.video.parent.name)
                report, time_map = found
            else:
                report = _render_into(ws, ctx.project_id, plan, paths, config, deadline)
                time_map = load_time_map(paths.time_map, output_sha256=report.output_sha256)
    return {"render_report": report, "time_map": time_map}


def cache_facts(ctx: StageContext) -> dict[str, Any]:
    """Return what the result depends on besides the edit plan, for ``cache_key_fields``.

    Args:
        ctx: Holds the ``edit_plan`` input.
    Returns:
        One value for each cache key field of the stage.
    Raises:
        RenderError: If the source is unknown, a tool is missing, or its version cannot be read.
    """
    config = _settings(ctx)
    with _render_errors_only():
        ws = MediaWorkspace(ctx.data_dir)
        report = ws.store.read_metadata(ctx.project_id, _plan(ctx).source_id)
        return {
            "source_sha256": report.sha256,
            "probe_report_sha256": content_sha256(report.model_dump(mode="json")),
            "render_config": config.model_dump(mode="json", exclude=set(NON_CONTENT_FIELDS)),
            "ffmpeg_version": _known_version(config.ffmpeg_path),
            "ffprobe_version": _known_version(config.ffprobe_path),
        }


def outputs_intact(ctx: StageContext, outputs: Mapping[str, BaseModel]) -> bool:
    """Check that the video of a cached result still exists and has the recorded content.

    Args:
        ctx: Names the project.
        outputs: The stored artifacts of the stage.
    Returns:
        ``False`` if the video is missing or changed, or belongs to another time map.
    """
    report, time_map = outputs["render_report"], outputs["time_map"]
    if not isinstance(report, RenderReport) or not isinstance(time_map, TimeMap):
        return False
    try:
        root = _renders_root(MediaWorkspace(ctx.data_dir), ctx.project_id)
        video = safe_join(root, report.output_file)
        time_map.require_output(report.output_sha256)
        return _has_content(video, report)
    except (OSError, IngestError, RenderError):
        return False


def register_render_stage() -> None:
    """Make the stage available to every ``StageRunner`` of this process."""
    register_stage(
        STAGE_ID, run, STAGE_VERSION, cache_facts=cache_facts, outputs_intact=outputs_intact
    )


# ---- inputs ------------------------------------------------------------------------------------
def _plan(ctx: StageContext) -> EditPlan:
    plan = ctx.inputs["edit_plan"]
    if not isinstance(plan, EditPlan):
        raise TypeError(f"the edit_plan input is a {type(plan).__name__}")
    return plan


def _settings(ctx: StageContext) -> RenderConfig:
    values = ctx.config.get(CONFIG_KEY) or {}
    if not isinstance(values, dict):
        raise RenderSettingsInvalid(f"'{CONFIG_KEY}' in the project config must be an object")
    # Anyone who can create a project over HTTP writes this config, and must not choose what is executed.
    forbidden = sorted(TOOL_FIELDS & values.keys())
    if forbidden:
        raise RenderSettingsInvalid(f"a project cannot set {', '.join(forbidden)}")
    try:
        return RenderConfig.model_validate(values)
    except ValidationError as exc:
        raise RenderSettingsInvalid(f"invalid render settings: {exc}") from exc


def _known_version(tool: str) -> str:
    version = tool_version(resolve_tool(tool))
    if version is None:
        # Cached under an unknown version, the result would survive an upgrade of the tool.
        raise RenderError(f"the version of {tool} could not be read")
    return version


@contextlib.contextmanager
def _render_errors_only() -> Iterator[None]:
    """Phase 2 errors are not ``EditorError``s, which are all that the CLI knows how to show."""
    try:
        yield
    except IngestError as exc:
        error = RenderError(str(exc))
        error.code, error.category, error.http_status = exc.code, exc.category, exc.http_status
        raise error from exc


# ---- the output folder -------------------------------------------------------------------------
def _renders_root(ws: MediaWorkspace, project_id: str) -> Path:
    return safe_join(ws.store.project_dir(project_id), RENDERS_DIR)


@contextlib.contextmanager
def _only_render(root: Path) -> Iterator[None]:
    """Hold the project's render lock. The system releases it if the process is killed."""
    lock = FileLock(root / _LOCK_NAME)
    if not lock.try_acquire():
        raise RenderInProgress("this project already has a render running")
    try:
        yield
    finally:
        lock.release()


def _sweep(root: Path) -> None:
    """Remove what killed renders left behind. Needs the lock, so nothing here is still in use."""
    for pattern in (f"{_OLD_PREFIX}*", f"*/{WORK_PREFIX}*"):
        for path in root.glob(pattern):
            shutil.rmtree(path, ignore_errors=True)
            logger.info("removed what an interrupted render left: %s", path.name)


def _finished_render(paths: OutputPaths) -> tuple[RenderReport, TimeMap] | None:
    """The render in this folder, if it is complete and its video is intact."""
    try:
        report = RenderReport.model_validate_json(paths.report.read_bytes())
        time_map = load_time_map(paths.time_map, output_sha256=report.output_sha256)
        return (report, time_map) if _has_content(paths.video, report) else None
    except (OSError, ValueError, RenderError):  # missing, unreadable, or the report of a failure
        return None


def _has_content(video: Path, report: RenderReport) -> bool:
    if not video.is_file() or video.stat().st_size != report.output_size_bytes:
        return False
    return sha256_file(video) == report.output_sha256


def _render_into(
    ws: MediaWorkspace,
    project_id: str,
    plan: EditPlan,
    paths: OutputPaths,
    config: RenderConfig,
    deadline: Deadline,
) -> RenderReport:
    folder = paths.video.parent
    _clear(folder, paths.root)
    folder.mkdir()
    try:
        return render_from_workspace(
            ws, project_id, plan, paths.video, config, output_root=paths.root, deadline=deadline
        )
    finally:
        with contextlib.suppress(OSError):
            folder.rmdir()  # only works if it is empty, which it is after an interruption


def _clear(folder: Path, root: Path) -> None:
    """Remove a failed, incomplete or damaged render."""
    if not folder.exists():
        return
    # Moved first: Windows refuses to move a folder with an open file, and then nothing has been deleted yet.
    aside = root / f"{_OLD_PREFIX}{uuid.uuid4().hex}"
    try:
        os.replace(folder, aside)
    except OSError as exc:
        message = f"the old render in {folder.name} is in use; close the video and try again"
        raise RenderFilesInUse(message) from exc
    shutil.rmtree(aside, ignore_errors=True)
