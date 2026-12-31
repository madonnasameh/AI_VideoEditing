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


@dataclass(frozen=True, slots=True)
class SegmentDrift:
    """How far one segment of a rendered file is from its planned time.

    Each value is the real time minus the planned time, in ms, rounded away from 0. It is ``None`` when the
    file has no such frame.
    """

    segment_index: int
    first_frame_ms: int | None
    last_frame_ms: int | None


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
    """Raised when a rendered file does not have the timing its plan predicts. Do not publish it.

    Attributes:
        problems: Every difference found, in plain words.
        drift: Drift of each segment. Empty if the timing of the file was not measured.
    """

    code = "TIME_MAP_MISMATCH"
    category = "verification"

    def __init__(self, problems: Sequence[str], drift: Sequence[SegmentDrift] = ()) -> None:
        self.problems = tuple(problems)
        self.drift = tuple(drift)
        super().__init__("; ".join(self.problems))


class TimeMapInvalid(RenderError):
    """Raised when a stored time map is not valid JSON or breaks its schema."""

    code = "TIME_MAP_INVALID"
    category = "validation"


class OutputExists(RenderError):
    """Raised when a file would have to be replaced. A new render needs a new output path."""

    code = "OUTPUT_EXISTS"
    category = "input"
    http_status = 409


class UnsafeOutputPath(RenderError):
    """Raised when the output would be the source video, or lies outside the output folder."""

    code = "UNSAFE_OUTPUT_PATH"
    category = "input"
    http_status = 400


class SourceChangedError(RenderError):
    """Raised when the source is not the file that the plan was made for, or changed during the render."""

    code = "SOURCE_CHANGED"
    category = "validation"
    http_status = 409


class RenderInProgress(RenderError):
    """Raised when the project already has a render running. Try again when it has ended."""

    code = "RENDER_IN_PROGRESS"
    category = "resource"
    http_status = 409


class RenderFilesInUse(RenderError):
    """Raised when an old render cannot be replaced, usually because a player has the video open."""

    code = "RENDER_FILES_IN_USE"
    category = "storage"
    http_status = 409


class RenderSettingsInvalid(RenderError):
    """Raised when the ``render`` part of the project config is not valid."""

    code = "RENDER_SETTINGS_INVALID"
    category = "validation"
    http_status = 422


class RenderToolFailed(RenderError):
    """Raised when FFmpeg reports a failure. ``str()`` holds local paths: log it, never send it to a client.

    Attributes:
        argv: The call that failed.
        returncode: Its exit code.
        stderr_tail: The last lines it wrote to stderr.
    """

    code = "RENDER_TOOL_FAILED"
    category = "tool"

    def __init__(self, argv: Sequence[str], returncode: int, stderr_tail: str) -> None:
        self.argv = tuple(argv)
        self.returncode = returncode
        self.stderr_tail = stderr_tail
        super().__init__(f"FFmpeg failed (exit {returncode})\n{list(argv)}\n{stderr_tail}")


class RenderTimeout(RenderError):
    """Raised when FFmpeg or ffprobe was stopped because it took too long.

    Attributes:
        argv: The call that was stopped. Empty if no FFmpeg call was running.
        stderr_tail: The last lines it wrote to stderr.
    """

    code = "RENDER_TIMEOUT"
    category = "tool"
    http_status = 504

    def __init__(self, message: str, argv: Sequence[str] = (), stderr_tail: str = "") -> None:
        self.argv = tuple(argv)
        self.stderr_tail = stderr_tail
        super().__init__(f"{message}\n{list(argv)}\n{stderr_tail}" if argv else message)


class RenderOutputInvalid(RenderError):
    """Raised when the rendered file is not what was asked for, although FFmpeg reported success."""

    code = "RENDER_OUTPUT_INVALID"
    category = "verification"

    def __init__(self, problems: Sequence[str]) -> None:
        self.problems = tuple(problems)
        super().__init__("; ".join(self.problems))
