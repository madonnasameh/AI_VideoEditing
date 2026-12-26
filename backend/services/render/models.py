"""Pydantic v2 model of the ``edit_plan`` artifact (the edit decision list, EDL).

Every range is half-open: ``start_ms`` is kept and ``end_ms`` is not (decision 0016). All times are integer
milliseconds on the source timeline of the original video, as defined by Phase 2. Convert times read from
``audio.wav`` or the proxy with ``MediaHandle`` before writing them here.

The models check every rule that needs only the plan. Rules that need the source are in ``validate.py``.
"""

from __future__ import annotations

from enum import StrEnum
from itertools import pairwise
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_core import PydanticCustomError

from backend.services.media.derive_models import Sha256
from backend.services.media.models import Rational

SUPPORTED_SPEED = 1.0

# Strict: decision 0002 rejects floats in time ranges, and Pydantic would otherwise accept 30000.0.
Ms = Annotated[int, Field(strict=True)]
Ticks = Annotated[int, Field(strict=True)]
FadeMs = Annotated[int, Field(strict=True, ge=0)]
SafeId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
VideoId = Annotated[str, Field(pattern=r"^vid_[0-9a-f]{32}$")]


class _Strict(BaseModel):
    # Attribute docstrings become the field descriptions in the exported JSON Schema.
    model_config = ConfigDict(extra="forbid", frozen=True, use_attribute_docstrings=True)


def _fail(code: str, message: str, clip_id: str | None = None) -> PydanticCustomError:
    # The text goes in as a value because Pydantic treats braces in a template as placeholders.
    return PydanticCustomError(code, "{text}", {"text": message, "clip_id": clip_id})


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

    @model_validator(mode="after")
    def _pts_has_a_time_base(self) -> TimeRange:
        has_pts = self.start_pts is not None or self.end_pts is not None
        if has_pts and self.time_base is None:
            raise _fail("PTS_WITHOUT_TIME_BASE", "start_pts and end_pts need a time_base")
        return self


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

    @model_validator(mode="after")
    def _is_playable(self) -> Clip:
        start, end = self.source.start_ms, self.source.end_ms
        if end <= start:
            message = f"clip '{self.id}': end_ms ({end}) must be greater than start_ms ({start})"
            raise _fail("CLIP_RANGE_EMPTY", message, self.id)
        if self.speed != SUPPORTED_SPEED:
            message = f"clip '{self.id}': speed {self.speed} is not supported yet; it must be 1.0"
            raise _fail("SPEED_NOT_SUPPORTED", message, self.id)
        fades = self.fade_in_ms + self.fade_out_ms
        if fades > self.duration_ms:
            message = f"clip '{self.id}': fades add up to {fades} ms but the clip is {self.duration_ms} ms"
            raise _fail("FADES_TOO_LONG", message, self.id)
        return self


class EditPlan(_Strict):
    """The ``edit_plan`` artifact: which parts of one source video are kept, in output order.

    ``schema_version`` 1 is the original format, which carried no number. Version 2 adds the number itself,
    ``plan_id``, ``parent_plan_id``, ``created_by``, two notes on each clip and three reserved fields.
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

    @model_validator(mode="after")
    def _ids_are_consistent(self) -> EditPlan:
        ids = [clip.id for clip in self.clips]
        for clip_id in ids:
            if ids.count(clip_id) > 1:
                raise _fail(
                    "DUPLICATE_CLIP_ID", f"clip id '{clip_id}' is used more than once", clip_id
                )
        for locked in self.locked_clip_ids or []:
            if locked not in ids:
                raise _fail(
                    "UNKNOWN_LOCKED_CLIP", f"locked clip '{locked}' is not in the plan", locked
                )
        if (self.version == 1) != (self.parent_plan_id is None):
            message = "version 1 must have no parent_plan_id, and every later version must have one"
            raise _fail("PARENT_MISMATCH", message)
        if self.parent_plan_id == self.plan_id:
            raise _fail("PARENT_MISMATCH", "a plan cannot be its own parent")
        return self

    @model_validator(mode="after")
    def _clips_are_in_order(self) -> EditPlan:
        for a, b in pairwise(self.clips):
            pair = f"clips '{a.id}' and '{b.id}'"
            if b.source.start_ms < a.source.start_ms:
                message = f"{pair} are not in chronological order"
                raise _fail("CLIPS_NOT_CHRONOLOGICAL", message, b.id)
            overlap = min(a.source.end_ms, b.source.end_ms) - b.source.start_ms
            if overlap > 0:
                message = f"{pair} overlap by {overlap} ms, from {b.source.start_ms} ms"
                raise _fail("CLIPS_OVERLAP", message, b.id)
            if overlap == 0 and (a.fade_out_ms or b.fade_in_ms):
                message = f"{pair} touch, so there is no cut to fade; remove the fades between them"
                raise _fail("FADE_WITHOUT_CUT", message, b.id)
        return self
