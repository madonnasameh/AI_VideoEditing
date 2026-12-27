"""Edit plan checks that report every problem with a code, and the ones that need the source video."""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from fractions import Fraction
from typing import Any

from pydantic import BaseModel, ValidationError

from backend.services.media.models import ProbeReport, VideoStreamInfo
from backend.services.media.probe_parse import parse_rational
from backend.services.render.config import EditPlanConfig
from backend.services.render.errors import EditPlanInvalid, PlanIssue
from backend.services.render.models import Clip, EditPlan, EditPlanShape
from backend.services.render.plan_rules import in_report_order, is_empty, plan_issues

logger = logging.getLogger(__name__)


def validate_edl(
    edl: EditPlan | Mapping[str, Any],
    probe_report: ProbeReport,
    cfg: EditPlanConfig | None = None,
) -> list[PlanIssue]:
    """List every problem of an edit plan. The same input always gives the same list.

    Two mistakes hide others, because checking further would give false errors: a field with the wrong type
    or missing (only such fields are listed), and a plan for another source (its clips are not compared
    with this video).

    This compares recorded facts and does not read the video. Before rendering,
    ``MediaWorkspace.verify_original_for_render`` must still re-hash the original.

    Args:
        edl: A plan, or the decoded JSON of one. Only JSON can hold an invalid plan.
        probe_report: The probe report of the video to be cut.
        cfg: Limits to apply. The defaults are used if it is ``None``.
    Returns:
        Problems of the whole plan first, then by clip. Empty if the plan is valid.
    """
    # Dumped first because model_copy() can put unchecked values into a plan.
    data = edl.model_dump(mode="json") if isinstance(edl, BaseModel) else edl
    try:
        plan = EditPlanShape.model_validate(data)
    except ValidationError as exc:
        return _shape_issues(exc)
    source_issues = _source_issues(plan, probe_report, cfg or EditPlanConfig())
    return in_report_order([*plan_issues(plan), *source_issues])


def parse_edit_plan(data: Any) -> EditPlan:
    """Validate parsed JSON as an edit plan. Checks every rule that needs only the plan.

    Args:
        data: The decoded ``edit_plan`` object.
    Returns:
        The immutable plan.
    Raises:
        EditPlanInvalid: With every issue found, if the data breaks the schema or a plan rule.
    """
    try:
        issues = plan_issues(EditPlanShape.model_validate(data))
    except ValidationError as exc:
        raise EditPlanInvalid(_shape_issues(exc)) from exc
    if issues:
        raise EditPlanInvalid(issues)
    return EditPlan.model_validate(data)


def check_against_source(plan: EditPlan, report: ProbeReport, cfg: EditPlanConfig) -> None:
    """Raise if a valid plan does not fit its source video or the configuration.

    Args:
        plan: A plan that already passed :func:`parse_edit_plan`.
        report: The probe report of the video that the plan names.
        cfg: Limits to apply.
    Raises:
        EditPlanInvalid: With every issue found, as listed by :func:`validate_edl`.
    """
    issues = validate_edl(plan, report, cfg)
    if issues:
        logger.info("edit plan %s rejected with %d issue(s)", plan.plan_id, len(issues))
        raise EditPlanInvalid(issues)


def video_limits_ms(video: VideoStreamInfo) -> tuple[int, int] | None:
    """Half-open limits of the video stream in source ms, or ``None`` if its end is unknown.

    The measured end is preferred. A missing start counts as 0, as in the Phase 2 source map.
    """
    start = video.start_time_ms or 0
    if video.packet_scan is not None and video.packet_scan.end_time_ms is not None:
        return start, video.packet_scan.end_time_ms
    return (start, start + video.duration_ms) if video.duration_ms is not None else None


def _shape_issues(exc: ValidationError) -> list[PlanIssue]:
    return in_report_order(_issue_from_pydantic(dict(error)) for error in exc.errors())


def _issue_from_pydantic(error: dict[str, Any]) -> PlanIssue:
    context = error.get("ctx") or {}
    if "text" in context:
        return PlanIssue(error["type"], context["text"])
    loc = error["loc"]
    in_a_clip = len(loc) > 1 and loc[0] == "clips" and isinstance(loc[1], int)
    where = ".".join(str(part) for part in loc) or "edit plan"
    message = f"{where}: {error['msg']}"
    return PlanIssue("SCHEMA_INVALID", message, clip_index=loc[1] if in_a_clip else None)


def _source_issues(
    plan: EditPlanShape, report: ProbeReport, cfg: EditPlanConfig
) -> list[PlanIssue]:
    # For another source, the clip limits would describe the wrong video.
    return list(_identity_issues(plan, report)) or list(_clip_issues(plan, report, cfg))


def _identity_issues(plan: EditPlanShape, report: ProbeReport) -> Iterator[PlanIssue]:
    if plan.source_id != report.source_id:
        message = f"the plan is for {plan.source_id}, not {report.source_id}"
        yield PlanIssue("SOURCE_ID_MISMATCH", message)
    if plan.source_sha256 != report.sha256:
        message = "source_sha256 does not match the video; the plan was made for a different file"
        yield PlanIssue("SOURCE_FINGERPRINT_MISMATCH", message)


def _clip_issues(
    plan: EditPlanShape, report: ProbeReport, cfg: EditPlanConfig
) -> Iterator[PlanIssue]:
    video = next((v for v in report.video_streams if v.index == report.selected_video_index), None)
    limits = video_limits_ms(video) if video is not None else None
    if video is None or limits is None:
        message = "the video stream's length is unknown, so clips cannot be checked"
        yield PlanIssue("SOURCE_LENGTH_UNKNOWN", message)
        return
    for index, clip in enumerate(plan.clips):
        yield from _range_issues(index, clip, limits, cfg)
        yield from _pts_issues(index, clip, video, cfg)


def _range_issues(
    index: int, clip: Clip, limits: tuple[int, int], cfg: EditPlanConfig
) -> Iterator[PlanIssue]:
    first, end = limits
    if clip.source.start_ms < first:
        message = f"clip '{clip.id}' starts at {clip.source.start_ms} ms but the video starts at {first} ms"
        yield PlanIssue("CLIP_BEFORE_SOURCE_START", message, clip.id, index)
    if clip.source.end_ms > end:
        message = f"clip '{clip.id}' ends at {clip.source.end_ms} ms but the video ends at {end} ms"
        yield PlanIssue("CLIP_PAST_SOURCE_END", message, clip.id, index)
    if not is_empty(clip) and clip.duration_ms < cfg.min_clip_ms:
        message = (
            f"clip '{clip.id}' is {clip.duration_ms} ms long; the minimum is {cfg.min_clip_ms} ms"
        )
        yield PlanIssue("CLIP_TOO_SHORT", message, clip.id, index)


def _pts_issues(
    index: int, clip: Clip, video: VideoStreamInfo, cfg: EditPlanConfig
) -> Iterator[PlanIssue]:
    source = clip.source
    if source.time_base is None:
        return
    base = parse_rational(source.time_base)
    if base is None or base != parse_rational(video.time_base):
        message = (
            f"clip '{clip.id}': time_base {source.time_base} is not the video's {video.time_base}"
        )
        yield PlanIssue("TIME_BASE_MISMATCH", message, clip.id, index)
        return
    tick_ms: Fraction = base * 1000
    pairs = (("start", source.start_pts, source.start_ms), ("end", source.end_pts, source.end_ms))
    for edge, pts, ms in pairs:
        if pts is not None and abs(pts * tick_ms - ms) > tick_ms + cfg.pts_tolerance_ms:
            message = f"clip '{clip.id}': {edge}_pts {pts} does not match {edge}_ms {ms}"
            yield PlanIssue("PTS_MISMATCH", message, clip.id, index)
