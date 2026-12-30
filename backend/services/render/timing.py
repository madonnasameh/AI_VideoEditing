"""The one place where Phase 3 converts between milliseconds, output frames, audio samples and FFmpeg times.

Everything is an exact fraction until the last step, then rounded half-up like Phase 2
(``floor(x + 1/2)``). Boundaries are always computed from the start of the output, never added up clip by
clip, so rounding errors cannot accumulate (REN-5).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from fractions import Fraction

from backend.services.render.models import EditPlan


@dataclass(frozen=True, slots=True)
class Run:
    """Touching clips, which render as one piece because there is no cut between them (REN-8)."""

    clip_ids: tuple[str, ...]
    start_ms: int
    end_ms: int


def round_half_up(value: Fraction) -> int:
    """Round to the nearest integer, with halves going up."""
    return math.floor(value + Fraction(1, 2))


def ms_to_frame(ms: int, rate: Fraction) -> int:
    """Frame boundary nearest to an output time. ``rate`` is in frames per second."""
    return round_half_up(ms * rate / 1000)


def frame_to_ms(frame: int, rate: Fraction) -> int:
    """Output time at which a frame starts, in ms. Within 0.5 ms of the exact time."""
    return round_half_up(frame * 1000 / rate)


def frame_to_sample(frame: int, rate: Fraction, sample_rate: int) -> int:
    """Audio sample at which a frame starts. Audio is cut or padded to this at every join."""
    return round_half_up(frame * sample_rate / rate)


def ms_to_sample(ms: int, sample_rate: int) -> int:
    """Audio sample nearest to a time. Exact for whole milliseconds at 48 kHz."""
    return round_half_up(Fraction(ms * sample_rate, 1000))


def ms_to_ffmpeg_s(ms: int) -> str:
    """Write a time for an FFmpeg option, such as ``"-0.040"``. Exact, because no float is involved."""
    seconds, rest = divmod(abs(ms), 1000)
    return f"{'-' if ms < 0 else ''}{seconds}.{rest:03d}"


def merge_touching_clips(plan: EditPlan) -> list[Run]:
    """Join clips that touch into runs, keeping their order."""
    runs: list[Run] = []
    for clip in plan.clips:
        start, end = clip.source.start_ms, clip.source.end_ms
        if runs and runs[-1].end_ms == start:
            last = runs.pop()
            runs.append(Run((*last.clip_ids, clip.id), last.start_ms, end))
        else:
            runs.append(Run((clip.id,), start, end))
    return runs
