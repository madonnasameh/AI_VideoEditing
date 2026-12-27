"""Pydantic v2 model of the ``edit_plan`` artifact (the edit decision list, EDL).

Every range is half-open: ``start_ms`` is kept and ``end_ms`` is not (decision 0016). All times are integer
milliseconds on the source timeline of the original video, as defined by Phase 2. Convert times read from
``audio.wav`` or the proxy with ``MediaHandle`` before writing them here.

``EditPlanShape`` checks types only. ``EditPlan`` also applies the rules in ``plan_rules.py``, so code that
holds an ``EditPlan`` holds a valid one. Rules that need the source are in ``validate.py``.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_core import PydanticCustomError

from backend.services.media.derive_models import Sha256
from backend.services.media.models import Rational
from backend.services.render.errors import EditPlanInvalid
from backend.services.render.plan_rules import SUPPORTED_SPEED, plan_issues

# Strict: decision 0002 rejects floats in time ranges, and Pydantic would otherwise accept 30000.0.
Ms = Annotated[int, Field(strict=True)]
Ticks = Annotated[int, Field(strict=True)]
FadeMs = Annotated[int, Field(strict=True, ge=0)]
SafeId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
VideoId = Annotated[str, Field(pattern=r"^vid_[0-9a-f]{32}$")]


class _Strict(BaseModel):
    # Attribute docstrings become the field descriptions in the exported JSON Schema.
    model_config = ConfigDict(extra="forbid", frozen=True, use_attribute_docstrings=True)


def _fail(code: str, message: str) -> PydanticCustomError:
    # The text goes in as a value because Pydantic treats braces in a template as placeholders.
    return PydanticCustomError(code, "{text}", {"text": message})


class CreatedBy(StrEnum):
    """What produced this version of the plan."""

    HUMAN = "human"
    GREEDY = "greedy"
    CP_SAT = "cp_sat"
    REPAIR = "repair"
    CUT_SAFETY = "cut_safety"  # CUT-1 writes a new version when it moves cuts


class TimeRange(_Strict):
    """Half-open interval ``[start_ms, end_ms)`` on the source timeline."""

    start_ms: Ms
    """First instant kept, in ms. Can be negative if the source video stream starts before 0."""
    end_ms: Ms
    """First instant not kept, in ms."""
    start_pts: Ticks | None = None
    """``start_ms`` as a PTS of the source video stream, in ``time_base`` ticks. Evidence only: cuts use ms."""
    end_pts: Ticks | None = None
    """``end_ms`` as a PTS of the source video stream, in ``time_base`` ticks. Evidence only: cuts use ms."""
    time_base: Rational | None = None
    """Seconds per tick, such as ``"1/90000"``. Required when a PTS is given."""


class Clip(_Strict):
    """One interval of the source that stays in the output."""

    id: SafeId
    """Unique in the plan. Keep it the same across plan versions, because locks refer to it."""
    source: TimeRange
    """The interval to keep, in ms on the source timeline."""
    operation: Literal["keep"]
    """What to do with the interval. Slide bridges (Phase 14) will add a value."""
    fade_in_ms: FadeMs = 0
    """Audio fade at the start, in ms, inside the clip. 0 means none. Does not change the clip length."""
    fade_out_ms: FadeMs = 0
    """Audio fade at the end, in ms, inside the clip. 0 means none. Does not change the clip length."""
    speed: float = SUPPORTED_SPEED
    """Reserved. Playback rate with no unit (2.0 is twice as fast). Must be 1.0."""
    teaching_unit_id: Annotated[str, Field(min_length=1)] | None = None
    """Knowledge graph teaching unit this clip comes from. Never used by the renderer."""
    reason: Annotated[str, Field(max_length=1000)] | None = None
    """Why the clip is kept, for the reviewer, in any language. Never used by the renderer."""

    @property
    def duration_ms(self) -> int:
        """Planned length in ms."""
        return self.source.end_ms - self.source.start_ms


class EditPlanShape(_Strict):
    """The fields of an edit plan with the right types, but possibly breaking plan rules.

    Exists so that every broken rule can be listed at once. Never store or render it: use ``EditPlan``.
    """

    schema_version: Literal[2] = 2
    """Version of this format. Not the plan revision, which is ``version``."""
    plan_id: SafeId
    """Identifies this version of the plan. Every new version gets a new ID."""
    parent_plan_id: SafeId | None = None
    """``plan_id`` of the version this one was made from. Null only for version 1."""
    version: Annotated[int, Field(strict=True, ge=1)]
    """Plan revision, counted from 1."""
    created_by: CreatedBy
    """What produced this version."""
    source_id: VideoId
    """Phase 2 video ID of the source."""
    source_sha256: Sha256
    """SHA-256 of the whole original file, as lowercase hex, copied from the probe report."""
    status: Literal["draft", "approved"]
    """Information only. Approval is the backend's record of this plan's hash (decision 0010), and changing
    this field changes that hash."""
    target_duration_ms: Annotated[int, Field(strict=True, gt=0)]
    """Output length the user asked for, in ms. The real planned length is ``planned_duration_ms``."""
    clips: Annotated[list[Clip], Field(min_length=1)]
    """Kept intervals. The list order is the output order. Chronological and not overlapping."""
    locked_clip_ids: list[SafeId] | None = None
    """IDs of clips that later automatic versions must not shorten or remove."""
    captions: None = None
    """Reserved for captions. Must be null."""
    overlays: None = None
    """Reserved for the overlay tracks of Phase 14. Must be null."""
    audio: None = None
    """Reserved for audio treatment beyond fades, such as loudness. Must be null."""

    @property
    def planned_duration_ms(self) -> int:
        """Sum of the clip lengths in ms. A rendered file is checked against this (NFR-2)."""
        return sum(clip.duration_ms for clip in self.clips)

    @field_validator("captions", "overlays", "audio", mode="before")
    @classmethod
    def _reserved_is_empty(cls, value: Any, info: Any) -> None:
        # An ignored instruction would give a video that differs from the approved plan.
        if value is not None:
            message = f"'{info.field_name}' is reserved for a later phase and must be null"
            raise _fail("RESERVED_FIELD_USED", message)


class EditPlan(EditPlanShape):
    """The ``edit_plan`` artifact: which parts of one source video are kept, in output order.

    ``schema_version`` 1 is the original format, which carried no number. Version 2 adds the number itself,
    ``plan_id``, ``parent_plan_id``, ``created_by``, two notes on each clip and three reserved fields.
    Version 1 is not read, because its missing IDs could only be invented (decision 0018).
    """

    @model_validator(mode="after")
    def _follows_plan_rules(self) -> EditPlan:
        issues = plan_issues(self)
        if issues:
            raise _fail(EditPlanInvalid.code, str(EditPlanInvalid(issues)))
        return self
