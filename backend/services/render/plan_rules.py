"""Every edit plan rule that needs only the plan, written once.

``EditPlan`` uses these rules to refuse an invalid plan, and ``validate_edl`` uses them to list all the
problems of a plan. They work on ``EditPlanShape``, whose fields have the right types but may break rules.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from itertools import pairwise
from typing import TYPE_CHECKING

from backend.services.render.errors import PlanIssue

if TYPE_CHECKING:  # models.py imports this module
    from backend.services.render.models import Clip, EditPlanShape

SUPPORTED_SPEED = 1.0


def plan_issues(plan: EditPlanShape) -> list[PlanIssue]:
    """Find every broken rule that can be seen without the source video.

    Args:
        plan: A plan whose fields have the right types.
    Returns:
        All problems, in the order of :func:`in_report_order`. Empty if the plan is valid.
    """
    issues = [*_identity_issues(plan)]
    for index, clip in enumerate(plan.clips):
        issues.extend(_clip_issues(index, clip))
    issues.extend(_order_issues(plan.clips))
    issues.extend(_overlap_issues(plan.clips))
    issues.extend(_touching_fade_issues(plan.clips))
    return in_report_order(issues)


def in_report_order(issues: Iterable[PlanIssue]) -> list[PlanIssue]:
    """Put problems of the whole plan first, then sort by clip. Keeps the order inside each group."""
    return sorted(issues, key=lambda i: -1 if i.clip_index is None else i.clip_index)


def is_empty(clip: Clip) -> bool:
    """Whether the clip keeps nothing. Rules that compare times skip it, to report one mistake once."""
    return clip.source.end_ms <= clip.source.start_ms


def _identity_issues(plan: EditPlanShape) -> Iterator[PlanIssue]:
    if (plan.version == 1) != (plan.parent_plan_id is None):
        message = "version 1 must have no parent_plan_id, and every later version must have one"
        yield PlanIssue("PARENT_MISMATCH", message)
    if plan.parent_plan_id == plan.plan_id:
        yield PlanIssue("PARENT_MISMATCH", "a plan cannot be its own parent")
    seen: set[str] = set()
    for index, clip in enumerate(plan.clips):
        if clip.id in seen:
            message = f"clip id '{clip.id}' is used more than once"
            yield PlanIssue("DUPLICATE_CLIP_ID", message, clip.id, index)
        seen.add(clip.id)
    for locked in plan.locked_clip_ids or []:
        if locked not in seen:
            message = f"locked clip '{locked}' is not in the plan"
            yield PlanIssue("UNKNOWN_LOCKED_CLIP", message, locked)


def _clip_issues(index: int, clip: Clip) -> Iterator[PlanIssue]:
    source = clip.source
    if is_empty(clip):
        message = (
            f"clip '{clip.id}': end_ms ({source.end_ms}) must be greater than "
            f"start_ms ({source.start_ms})"
        )
        yield PlanIssue("CLIP_RANGE_EMPTY", message, clip.id, index)
    if clip.speed != SUPPORTED_SPEED:
        message = f"clip '{clip.id}': speed {clip.speed} is not supported yet; it must be 1.0"
        yield PlanIssue("SPEED_NOT_SUPPORTED", message, clip.id, index)
    fades = clip.fade_in_ms + clip.fade_out_ms
    if not is_empty(clip) and fades > clip.duration_ms:
        message = (
            f"clip '{clip.id}': fades add up to {fades} ms but the clip is {clip.duration_ms} ms"
        )
        yield PlanIssue("FADES_TOO_LONG", message, clip.id, index)
    has_pts = source.start_pts is not None or source.end_pts is not None
    if has_pts and source.time_base is None:
        message = "start_pts and end_pts need a time_base"
        yield PlanIssue("PTS_WITHOUT_TIME_BASE", message, clip.id, index)


def _order_issues(clips: list[Clip]) -> Iterator[PlanIssue]:
    for (_, a), (index, b) in pairwise(_kept(clips)):
        if b.source.start_ms < a.source.start_ms:
            message = f"clips '{a.id}' and '{b.id}' are not in chronological order"
            yield PlanIssue("CLIPS_NOT_CHRONOLOGICAL", message, b.id, index)


def _overlap_issues(clips: list[Clip]) -> Iterator[PlanIssue]:
    # Sorted by time, not list order, so a clip in the wrong place cannot hide an overlap.
    by_time = sorted(_kept(clips), key=lambda item: item[1].source.start_ms)
    # Comparing only neighbours would miss a third clip inside a long first one.
    furthest: tuple[int, Clip] | None = None
    for item in by_time:
        if furthest is None:
            furthest = item
            continue
        start = item[1].source.start_ms
        overlap = min(furthest[1].source.end_ms, item[1].source.end_ms) - start
        if overlap > 0:
            (_, a), (index, b) = sorted((furthest, item), key=lambda pair: pair[0])
            message = f"clips '{a.id}' and '{b.id}' overlap by {overlap} ms, from {start} ms"
            yield PlanIssue("CLIPS_OVERLAP", message, b.id, index)
        if item[1].source.end_ms > furthest[1].source.end_ms:
            furthest = item


def _touching_fade_issues(clips: list[Clip]) -> Iterator[PlanIssue]:
    for (_, a), (index, b) in pairwise(_kept(clips)):
        if a.source.end_ms == b.source.start_ms and (a.fade_out_ms or b.fade_in_ms):
            message = (
                f"clips '{a.id}' and '{b.id}' touch, so there is no cut to fade; "
                "remove the fades between them"
            )
            yield PlanIssue("FADE_WITHOUT_CUT", message, b.id, index)


def _kept(clips: list[Clip]) -> list[tuple[int, Clip]]:
    return [(index, clip) for index, clip in enumerate(clips) if not is_empty(clip)]
