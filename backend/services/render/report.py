"""Pydantic v2 models of a render's result: the ``render_report`` artifact, and the report of a failure.

Both are saved as ``<name>.render_report.json`` and differ in ``status``. Only a success is an artifact type, so
a failure cannot be stored, cached or read by a later stage (decision 0024).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated, Literal

from pydantic import Field

from backend.services.media.derive_models import Sha256
from backend.services.media.errors import IngestError
from backend.services.media.models import Rational
from backend.services.render.config import RenderConfig
from backend.services.render.errors import (
    EditPlanInvalid,
    RenderError,
    RenderOutputInvalid,
    RenderTimeout,
    RenderToolFailed,
    TimeMapMismatch,
)
from backend.services.render.models import SafeId, VideoId, _Strict

NonNegMs = Annotated[int, Field(strict=True, ge=0)]


class RenderReport(_Strict):
    """Written only for a render that passed every check, so its existence means success.

    ``argv`` and ``filter_graph`` can hold local paths. Do not send them to a client.
    """

    schema_version: Literal[3] = 3
    """Version of this format. Version 3 added ``status`` and ``output_file``."""
    status: Literal["succeeded"] = "succeeded"
    """Tells this file apart from a :class:`FailedRenderReport`."""
    output_file: Annotated[str, Field(min_length=1)]
    """Path of the rendered video inside the output folder, with ``/`` between its parts."""
    plan_id: SafeId
    """``plan_id`` of the edit plan."""
    plan_version: Annotated[int, Field(strict=True, ge=1)]
    """``version`` of the edit plan."""
    edit_plan_sha256: Sha256
    """Content hash of the edit plan, the same value that an approval records (decision 0010)."""
    source_id: VideoId
    """Phase 2 video ID of the source."""
    source_sha256: Sha256
    """SHA-256 of the original file, checked before the render."""
    source_size_bytes: Annotated[int, Field(strict=True, ge=0)]
    """Size of the original file, in bytes."""
    probe_report_sha256: Sha256
    """Content hash of the probe report that was used (decision 0012)."""
    output_sha256: Sha256
    """SHA-256 of the rendered video. The time map names the same value."""
    output_size_bytes: Annotated[int, Field(strict=True, gt=0)]
    """Size of the rendered video, in bytes."""
    duration_ms: Annotated[int, Field(strict=True, gt=0)]
    """Measured length of the rendered file, in ms."""
    duration_error_ms: Annotated[int, Field(strict=True)]
    """``duration_ms`` minus the length in the plan, in ms. Not 0 when the plan is not whole frames."""
    video_duration_ms: NonNegMs
    """Measured length of the video stream, in ms."""
    audio_duration_ms: NonNegMs | None
    """Measured length of the audio stream, in ms. Null if the video has no audio."""
    frame_rate: Rational
    """Constant output frame rate, in frames per second."""
    width: Annotated[int, Field(strict=True, gt=0)]
    """Output width, in pixels."""
    height: Annotated[int, Field(strict=True, gt=0)]
    """Output height, in pixels."""
    decode_ok: bool
    """Whether the whole output was decoded without an error."""
    argv: Annotated[list[str], Field(min_length=1)]
    """The FFmpeg call. It names temporary files that no longer exist."""
    filter_graph: str
    """Content of the filter graph file that ``argv`` names."""
    ffmpeg_version: str | None
    """Version of the FFmpeg that rendered. Null if it could not be read."""
    ffprobe_version: str | None
    """Version of the ffprobe that measured. Null if it could not be read."""
    wall_time_ms: NonNegMs
    """How long the FFmpeg call took, in ms. Does not include hashing and checking."""
    settings: RenderConfig
    """The configuration of the render."""
    warnings: list[str]
    """Things a reviewer should know, each as ``CODE: message``."""


class RenderFailure(_Strict):
    """Why a render failed. ``message``, ``problems``, ``argv`` and ``stderr_tail`` can hold local paths."""

    code: str
    """Stable name of the error, such as ``RENDER_TIMEOUT``."""
    category: str
    """Kind of error, such as ``tool`` or ``verification``."""
    message: str
    """What went wrong, in one line."""
    problems: list[str]
    """Every problem found, if a check can find several. Otherwise empty."""
    argv: list[str] | None
    """The FFmpeg call that failed. Null if no call failed."""
    returncode: int | None
    """Exit code of that call. Null if it was stopped or no call failed."""
    stderr_tail: str | None
    """Last lines that the call wrote to stderr. Null if no call failed."""


class FailedRenderReport(_Strict):
    """Saved instead of a :class:`RenderReport` when a render fails. There is no video beside it."""

    schema_version: Literal[3] = 3
    """Version of this format, shared with :class:`RenderReport`."""
    status: Literal["failed"] = "failed"
    """Tells this file apart from a :class:`RenderReport`."""
    plan_id: SafeId
    """``plan_id`` of the edit plan."""
    plan_version: Annotated[int, Field(strict=True, ge=1)]
    """``version`` of the edit plan."""
    edit_plan_sha256: Sha256
    """Content hash of the edit plan."""
    source_id: VideoId
    """Phase 2 video ID of the source."""
    source_sha256: Sha256
    """SHA-256 that the plan expects of the original file."""
    ffmpeg_version: str | None
    """Version of FFmpeg. Null if it could not be read."""
    settings: RenderConfig
    """The configuration of the render."""
    error: RenderFailure
    """What went wrong."""


def failure_from(exc: Exception) -> RenderFailure:
    """Describe an exception as data.

    Args:
        exc: Any error that ended a render.
    Returns:
        Its code, message and evidence. An error without a code gets ``INTERNAL_ERROR``.
    """
    known = isinstance(exc, RenderError | IngestError)
    lines = str(exc).splitlines()
    called = isinstance(exc, RenderToolFailed | RenderTimeout) and bool(exc.argv)
    return RenderFailure(
        code=exc.code if known else "INTERNAL_ERROR",
        category=exc.category if known else "internal",
        message=lines[0] if known and lines else f"{type(exc).__name__}: {exc}",
        problems=list(_problems(exc)),
        argv=list(exc.argv) if called else None,
        returncode=exc.returncode if isinstance(exc, RenderToolFailed) else None,
        stderr_tail=exc.stderr_tail if called else None,
    )


def _problems(exc: Exception) -> Iterator[str]:
    if isinstance(exc, RenderOutputInvalid | TimeMapMismatch):
        yield from exc.problems
    elif isinstance(exc, EditPlanInvalid):
        yield from (f"{issue.code}: {issue.message}" for issue in exc.issues)
