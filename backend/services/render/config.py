"""Settings for edit plan checks, kept apart from the logic (same pattern as ``media/config.py``)."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


class EditPlanConfig(BaseModel):
    """Limits used when a plan is written or checked. Never read while rendering a plan."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # Shorter clips are usually a planner mistake. Provisional: not measured on real lectures.
    min_clip_ms: Annotated[int, Field(gt=0)] = 500
    # Written into the plan by cut safety (CUT-7), so an approved plan already holds its real fades.
    default_fade_ms: Annotated[int, Field(ge=0)] = 10
    # Added to one tick of the stream's time base when a PTS is compared with its ms value (EDL-8).
    pts_tolerance_ms: Annotated[int, Field(ge=0)] = 1


class TimeMapConfig(BaseModel):
    """Tolerances for comparing a rendered file with its planned time map."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # The output has a constant frame rate, so only container time base rounding is allowed.
    frame_time_tolerance_ms: Annotated[int, Field(ge=0)] = 1
    # NFR-4. Also covers the last AAC packet, which can run 1023 samples (21 ms) past the video.
    av_tolerance_ms: Annotated[int, Field(ge=0)] = 40
