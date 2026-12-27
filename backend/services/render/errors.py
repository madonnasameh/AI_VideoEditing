"""Typed errors for Phase 3. Each has a stable ``code``, like the errors in ``media/errors.py``."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from backend.core.errors import EditorError


@dataclass(frozen=True, slots=True)
class PlanIssue:
    """One broken rule.

    ``clip_index`` is the position in ``clips``, from 0. It is ``None`` when the problem is about the whole
    plan. When two clips disagree, it is the one later in the list. ``clip_id`` can also name a locked clip
    that is missing from the plan, and is ``None`` when a clip is too malformed to be read.
    """

    code: str
    message: str
    clip_id: str | None = None
    clip_index: int | None = None


class RenderError(EditorError):
    """Base class for all Phase 3 failures."""

    code: str = "RENDER_ERROR"
    category: str = "internal"
    http_status: int = 500


class EditPlanInvalid(RenderError):
    """Raised when an edit plan breaks one or more rules. ``issues`` lists them."""

    code = "EDIT_PLAN_INVALID"
    category = "validation"
    http_status = 422

    def __init__(self, issues: Sequence[PlanIssue]) -> None:
        self.issues = tuple(issues)
        super().__init__("; ".join(f"{i.code}: {i.message}" for i in self.issues))


class TimeMapMismatch(RenderError):
    """Raised when a rendered file does not have the timing its plan predicts. Do not publish it."""

    code = "TIME_MAP_MISMATCH"
    category = "verification"

    def __init__(self, problems: Sequence[str]) -> None:
        self.problems = tuple(problems)
        super().__init__("; ".join(self.problems))
