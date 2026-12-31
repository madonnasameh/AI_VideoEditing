"""Settings for Phase 3, kept apart from the logic (same pattern as ``media/config.py``)."""

from __future__ import annotations

from fractions import Fraction
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.services.media.config import X264Preset
from backend.services.media.models import Rational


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


class RenderConfig(BaseModel):
    """Encoder settings, tools, timeouts and checks for one render. Recorded in ``render_report``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"

    # Frame rate (decisions 0020 and 0027). The output is always constant, as the time map requires.
    max_frame_rate: Rational = "60/1"
    # Cuts are rounded to whole frames, so a rate of 1 fps could move one by half a second. At 20 fps the
    # rounding changes the length by 25 ms at most, and 23.976 fps is not touched.
    min_frame_rate: Rational = "20/1"
    vfr_frame_rate: Rational = "30/1"

    # A frame that starts this soon after an output time already counts as shown (decision 0022). Cut times
    # and Matroska timestamps are both rounded to whole ms, up to 0.5 ms each.
    frame_rounding_ms: Annotated[int, Field(ge=0, le=2)] = 1

    # Video. libx264 on the CPU, because hardware encoders give different files on different machines.
    video_codec: Literal["libx264"] = "libx264"
    crf: Annotated[int, Field(ge=0, le=51)] = 20
    preset: X264Preset = "veryfast"
    pixel_format: Literal["yuv420p"] = "yuv420p"  # the only one every browser plays

    # Audio.
    audio_codec: Literal["aac"] = "aac"
    audio_bitrate_bps: Annotated[int, Field(ge=32_000, le=512_000)] = 160_000
    audio_sample_rate: Literal[44_100, 48_000] = 48_000
    max_audio_channels: Annotated[int, Field(ge=1, le=2)] = 2
    # Silence added after the source audio, beyond the last cut, so that rounding never runs out of samples.
    audio_tail_ms: Annotated[int, Field(ge=100)] = 1_000

    faststart: bool = True  # index first, so that a browser can play while it downloads

    # Timeouts scale with the media: max(floor, per_media_s * seconds), capped.
    # The cap is the timeout of the render stage in lecture-edit.yaml.
    timeout_floor_s: Annotated[float, Field(gt=0)] = 120.0
    timeout_per_media_s: Annotated[float, Field(gt=0)] = 2.0
    timeout_cap_s: Annotated[float, Field(gt=0)] = 21_600.0
    probe_timeout_s: Annotated[float, Field(gt=0)] = 600.0
    stderr_tail_lines: Annotated[int, Field(gt=0)] = 50

    # NFR-2. Largest difference between the approved length and the length after rounding to frames.
    length_tolerance_ms: Annotated[int, Field(ge=0)] = 50

    min_output_bytes: Annotated[int, Field(gt=0)] = 1_000
    edit_plan: EditPlanConfig = Field(default_factory=EditPlanConfig)
    time_map: TimeMapConfig = Field(default_factory=TimeMapConfig)

    @model_validator(mode="after")
    def _frame_rate_limits_leave_room(self) -> RenderConfig:
        # Otherwise some rates have no whole multiple or divisor between the limits.
        if Fraction(self.min_frame_rate) * 2 > Fraction(self.max_frame_rate):
            raise ValueError("min_frame_rate must be at most half of max_frame_rate")
        return self
