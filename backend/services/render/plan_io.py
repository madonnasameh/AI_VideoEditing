"""Hand-written edit plans: build one from times, and load or save it as a plain JSON file.

Pipeline stages must use ``ArtifactStore`` instead, because an approval refers to the hash that it stores
(decision 0010).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

from backend.services.media.models import ProbeReport
from backend.services.media.store import atomic_write_json
from backend.services.render.errors import EditPlanInvalid, PlanIssue
from backend.services.render.models import CreatedBy, EditPlan
from backend.services.render.validate import parse_edit_plan


def total_output_duration_ms(edl: EditPlan) -> int:
    """Return the planned output length in ms, which is the sum of the clip lengths.

    The rendered length is rounded to a whole frame: see ``TimeMapping.output_duration_ms``.
    """
    return edl.planned_duration_ms


def load_edit_plan(path: Path) -> EditPlan:
    """Read a plan file and check every rule that needs only the plan.

    Args:
        path: A UTF-8 JSON file, with or without a byte-order mark (some Windows editors add one).
    Returns:
        The immutable plan. Compare it with its video using ``validate_edl``.
    Raises:
        FileNotFoundError: If there is no such file.
        EditPlanInvalid: If the file is not JSON, or the plan breaks the schema or a rule.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError as exc:  # invalid JSON or invalid UTF-8
        issue = PlanIssue("JSON_INVALID", f"{path.name} is not valid UTF-8 JSON: {exc}")
        raise EditPlanInvalid([issue]) from exc
    return parse_edit_plan(data)


def save_edit_plan(edl: EditPlan, path: Path) -> None:
    """Write a plan to a new file, atomically. A changed plan needs a new file and a new ``plan_id``.

    Args:
        edl: The plan to write. It is checked again, because ``model_copy`` skips validation.
        path: The file to create, in an existing folder.
    Raises:
        EditPlanInvalid: If the plan breaks the schema or a rule.
        FileExistsError: If ``path`` already exists.
        OSError: If the file cannot be written.
    """
    checked = parse_edit_plan(edl.model_dump(mode="json"))
    if path.exists():
        raise FileExistsError(f"{path} already exists, and saved edit plans are never rewritten")
    atomic_write_json(path, checked)


def from_manual_clips(
    clips: Sequence[tuple[int, int]],
    probe_report: ProbeReport,
    *,
    plan_id: str,
    target_duration_ms: int | None = None,
) -> EditPlan:
    """Build a first draft plan from hand-written times. Clips are named ``c1``, ``c2`` and so on.

    Args:
        clips: ``(start_ms, end_ms)`` pairs on the source timeline, in output order. The end is not kept.
        probe_report: The probe report of the video, which identifies the source.
        plan_id: ID of the new plan.
        target_duration_ms: Length that was asked for. The total length of the clips if ``None``.
    Returns:
        A valid plan without fades. Compare it with the video using ``validate_edl``.
    Raises:
        EditPlanInvalid: With every issue found, if a time is not an integer or a plan rule is broken.
    """
    if target_duration_ms is None:
        target_duration_ms = _default_target_ms(clips)
    return parse_edit_plan(
        {
            "plan_id": plan_id,
            "version": 1,
            "created_by": CreatedBy.HUMAN,
            "source_id": probe_report.source_id,
            "source_sha256": probe_report.sha256,
            "status": "draft",
            "target_duration_ms": target_duration_ms,
            "clips": [
                {"id": f"c{n}", "operation": "keep", "source": {"start_ms": start, "end_ms": end}}
                for n, (start, end) in enumerate(clips, start=1)
            ],
        }
    )


def _default_target_ms(clips: Sequence[tuple[int, int]]) -> int:
    total = sum(
        end - start for start, end in clips if isinstance(start, int) and isinstance(end, int)
    )
    # A bad clip must be reported as a bad clip, not as a target of 0.
    return max(total, 1)
