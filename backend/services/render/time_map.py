"""Source <-> output time map: the only place that converts between lecture time and edited video time.

Within a segment, ``source_ms - output_ms`` is constant, so every lookup is one integer addition. Points and
intervals behave differently at a cut, because ranges are half-open (decision 0016): convert a range with
:meth:`TimeMapping.map_interval`, never by converting its two ends.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from itertools import pairwise
from math import ceil
from typing import Annotated, Literal

from pydantic import Field, model_validator

from backend.core.cache import content_sha256
from backend.services.media.derive_models import Sha256
from backend.services.media.models import Rational
from backend.services.render.config import TimeMapConfig
from backend.services.render.errors import TimeMapMismatch
from backend.services.render.models import EditPlan, Ms, SafeId, VideoId, _fail, _Strict
from backend.services.render.timing import frame_to_ms, merge_touching_clips, ms_to_frame

OutputMs = Annotated[int, Field(strict=True, ge=0)]
FrameNumber = Annotated[int, Field(strict=True, ge=0)]


@dataclass(frozen=True, slots=True)
class OutputInterval:
    """One half-open piece of the output, in ms, and the index of its segment."""

    start_ms: int
    end_ms: int
    segment_index: int


@dataclass(frozen=True, slots=True)
class MeasuredOutput:
    """Timestamps read from the rendered file. ``frame_pts`` are in ``time_base`` ticks, in display order.

    Both audio times are ``None`` when the file has no audio (decision 0021).
    """

    frame_pts: Sequence[int]
    time_base: Fraction
    audio_start_ms: int | None
    audio_end_ms: int | None


class Segment(_Strict):
    """One continuous piece of the source in the output. All ranges are half-open."""

    output_start_ms: OutputMs
    """Start in the output, in ms, rounded from ``output_start_frame``."""
    output_end_ms: OutputMs
    """End in the output, in ms, rounded from ``output_end_frame``."""
    source_start_ms: Ms
    """Source time shown at ``output_start_ms``, in ms. Exactly the start in the plan."""
    source_end_ms: Ms
    """Source time reached by the last frame, in ms. Up to one frame before or after the plan's end."""
    planned_source_end_ms: Ms
    """End in the plan, in ms. Material after it was removed, even where the last frame runs past it."""
    output_start_frame: FrameNumber
    """First output frame. Exact, unlike the ms value."""
    output_end_frame: FrameNumber
    """First output frame after the segment. Exact, unlike the ms value."""
    clip_ids: Annotated[list[SafeId], Field(min_length=1)]
    """Edit plan clips in this segment. More than one when clips touch."""

    @property
    def offset_ms(self) -> int:
        """``source_ms = output_ms + offset_ms`` everywhere in the segment."""
        return self.source_start_ms - self.output_start_ms

    @property
    def kept_end_ms(self) -> int:
        """End of the source material that is both planned and present in the output."""
        return min(self.source_end_ms, self.planned_source_end_ms)

    @model_validator(mode="after")
    def _is_continuous(self) -> Segment:
        output = self.output_end_ms - self.output_start_ms
        if output <= 0 or output != self.source_end_ms - self.source_start_ms:
            message = "a segment must have the same length, above 0, in the source and the output"
            raise _fail("SEGMENT_LENGTH_MISMATCH", message)
        if self.planned_source_end_ms <= self.source_start_ms:
            raise _fail(
                "SEGMENT_LENGTH_MISMATCH", "a segment's planned end must be after its start"
            )
        return self


class TimeMapping(_Strict):
    """The mapping itself. Enough for previews; a published render stores a :class:`TimeMap`."""

    frame_rate: Rational
    """Constant output frame rate, in frames per second, such as ``"30000/1001"``."""
    output_duration_ms: Annotated[int, Field(strict=True, gt=0)]
    """Length of the output video, in ms."""
    segments: Annotated[list[Segment], Field(min_length=1)]
    """Segments in output order. They start at 0 and leave no gap."""

    def source_to_output(self, source_ms: int) -> int | None:
        """Convert one source instant.

        Args:
            source_ms: Time on the Phase 2 source timeline.
        Returns:
            The output time, or ``None`` if this instant is not in the output. The end of a segment is
            already removed, so it gives ``None``.
        Raises:
            TypeError: If ``source_ms`` is not an integer.
        """
        _require_ms(source_ms)
        index = bisect_right(self.segments, source_ms, key=lambda s: s.source_start_ms) - 1
        if index < 0 or source_ms >= self.segments[index].kept_end_ms:
            return None
        return source_ms - self.segments[index].offset_ms

    def output_to_source(self, output_ms: int) -> int:
        """Convert one output instant. At a join, the later segment is used.

        Args:
            output_ms: Time in the output, from 0 up to but not including ``output_duration_ms``.
        Returns:
            The source time.
        Raises:
            TypeError: If ``output_ms`` is not an integer.
            ValueError: If ``output_ms`` is outside the output.
        """
        _require_ms(output_ms)
        if not 0 <= output_ms < self.output_duration_ms:
            raise ValueError(
                f"{output_ms} ms is outside the output, 0 to {self.output_duration_ms} ms"
            )
        index = bisect_right(self.segments, output_ms, key=lambda s: s.output_start_ms) - 1
        return output_ms + self.segments[index].offset_ms

    def map_interval(self, source_start_ms: int, source_end_ms: int) -> list[OutputInterval]:
        """Convert a half-open source range, such as a word, sentence or teaching unit.

        Args:
            source_start_ms: First source instant in the range.
            source_end_ms: First source instant after the range.
        Returns:
            One piece per segment that holds part of the range, in output order. Empty if all of it was
            removed. Pieces on both sides of a cut are not merged, although they touch in the output.
        Raises:
            TypeError: If a time is not an integer.
            ValueError: If the range is empty or reversed.
        """
        _require_ms(source_start_ms)
        _require_ms(source_end_ms)
        if source_end_ms <= source_start_ms:
            raise ValueError(f"empty source range {source_start_ms} to {source_end_ms} ms")
        pieces = []
        for index, segment in enumerate(self.segments):
            start = max(source_start_ms, segment.source_start_ms)
            end = min(source_end_ms, segment.kept_end_ms)
            if start < end:
                offset = segment.offset_ms
                pieces.append(OutputInterval(start - offset, end - offset, index))
        return pieces

    @model_validator(mode="after")
    def _output_is_contiguous(self) -> TimeMapping:
        rate = Fraction(self.frame_rate)
        if rate <= 0:
            raise _fail("FRAME_RATE_INVALID", "frame_rate must be above 0")
        if self.segments[0].output_start_frame != 0:
            raise _fail("OUTPUT_NOT_CONTIGUOUS", "the first segment must start at frame 0")
        for a, b in pairwise(self.segments):
            if a.output_end_frame != b.output_start_frame:
                raise _fail("OUTPUT_NOT_CONTIGUOUS", "segments must touch in the output")
            if b.source_start_ms <= a.planned_source_end_ms:
                raise _fail("SOURCE_NOT_MONOTONIC", "segments must move forward in the source")
        if self.output_duration_ms != self.segments[-1].output_end_ms:
            message = "output_duration_ms must be the end of the last segment"
            raise _fail("OUTPUT_DURATION_MISMATCH", message)
        for segment in self.segments:
            _check_segment_rounding(segment, rate)
        return self


class RenderCheck(_Strict):
    """Proof that the rendered file has the timing in the map. Written only when every check passed."""

    frames_measured: FrameNumber
    """Video frames found in the rendered file. Equal to the last ``output_end_frame``."""
    max_frame_error_ms: OutputMs
    """Largest difference between a frame's real and expected time, in ms, rounded up."""
    frame_time_tolerance_ms: OutputMs
    """Largest frame time difference that was allowed, in ms."""
    audio_start_ms: Ms | None
    """Start of the output audio stream, in ms. Null if the video has no audio."""
    audio_end_ms: Ms | None
    """End of the output audio stream, in ms. AAC can end slightly after the video. Null without audio."""


class TimeMap(TimeMapping):
    """The ``time_map`` artifact: the mapping, the files it belongs to, and proof that it was checked."""

    schema_version: Literal[1] = 1
    """Version of this format."""
    source_id: VideoId
    """Phase 2 video ID of the source."""
    source_sha256: Sha256
    """SHA-256 of the original file."""
    edit_plan_sha256: Sha256
    """Content hash of the edit plan, the same value that an approval records (decision 0010)."""
    output_sha256: Sha256
    """SHA-256 of the rendered video that this map describes."""
    render_check: RenderCheck
    """Comparison of this map with the timestamps of the rendered video."""

    def require_output(self, output_sha256: str) -> None:
        """Raise ``TimeMapMismatch`` if this map describes a different video (MAP-7)."""
        if output_sha256 != self.output_sha256:
            raise TimeMapMismatch(["this time map belongs to a different rendered video"])


def plan_time_mapping(plan: EditPlan, frame_rate: str) -> TimeMapping:
    """Calculate the mapping that a correct render of ``plan`` must have. Reads no media.

    Args:
        plan: A validated edit plan.
        frame_rate: Constant output frame rate as a fraction, such as ``"30000/1001"``.
    Returns:
        The planned mapping. The renderer must use its frame numbers.
    """
    rate = Fraction(frame_rate)
    segments: list[Segment] = []
    planned_ms = 0
    first_frame = 0
    for run in merge_touching_clips(plan):
        planned_ms += run.end_ms - run.start_ms
        end_frame = ms_to_frame(planned_ms, rate)
        start_ms, end_ms = frame_to_ms(first_frame, rate), frame_to_ms(end_frame, rate)
        segments.append(
            Segment(
                output_start_ms=start_ms,
                output_end_ms=end_ms,
                source_start_ms=run.start_ms,
                source_end_ms=run.start_ms + end_ms - start_ms,
                planned_source_end_ms=run.end_ms,
                output_start_frame=first_frame,
                output_end_frame=end_frame,
                clip_ids=list(run.clip_ids),
            )
        )
        first_frame = end_frame
    return TimeMapping(
        frame_rate=frame_rate, output_duration_ms=segments[-1].output_end_ms, segments=segments
    )


def check_render(mapping: TimeMapping, measured: MeasuredOutput, cfg: TimeMapConfig) -> RenderCheck:
    """Compare a planned mapping with the timestamps of the rendered file.

    Args:
        mapping: The mapping that the renderer was given.
        measured: Timestamps read from the rendered file.
        cfg: Tolerances.
    Returns:
        The evidence to store in the artifact.
    Raises:
        TimeMapMismatch: If the file differs from the plan. The map is never adjusted to fit the file.
    """
    rate = Fraction(mapping.frame_rate)
    expected = mapping.segments[-1].output_end_frame
    found = len(measured.frame_pts)
    errors = [abs(pts * measured.time_base - n / rate) for n, pts in enumerate(measured.frame_pts)]
    worst_ms = ceil(max(errors, default=Fraction(0)) * 1000)
    problems = []
    if found != expected:
        problems.append(f"the output has {found} frames, expected {expected}")
    if worst_ms > cfg.frame_time_tolerance_ms:
        problems.append(f"a frame is {worst_ms} ms from its expected time")
    problems.extend(_audio_problems(mapping, measured, cfg))
    if problems:
        raise TimeMapMismatch(problems)
    return RenderCheck(
        frames_measured=found,
        max_frame_error_ms=worst_ms,
        frame_time_tolerance_ms=cfg.frame_time_tolerance_ms,
        audio_start_ms=measured.audio_start_ms,
        audio_end_ms=measured.audio_end_ms,
    )


def build_time_map(
    plan: EditPlan, mapping: TimeMapping, check: RenderCheck, output_sha256: str
) -> TimeMap:
    """Combine a checked mapping with the identities it belongs to, ready to be stored."""
    return TimeMap(
        frame_rate=mapping.frame_rate,
        output_duration_ms=mapping.output_duration_ms,
        segments=mapping.segments,
        source_id=plan.source_id,
        source_sha256=plan.source_sha256,
        edit_plan_sha256=content_sha256(plan.model_dump(mode="json")),
        output_sha256=output_sha256,
        render_check=check,
    )


def _audio_problems(
    mapping: TimeMapping, measured: MeasuredOutput, cfg: TimeMapConfig
) -> list[str]:
    start, end = measured.audio_start_ms, measured.audio_end_ms
    if start is None and end is None:
        return []  # whether the file should have audio is checked by output_check.py
    if start is None or end is None:
        return ["the length of the audio could not be measured"]
    problems = []
    if abs(start) > cfg.av_tolerance_ms:
        problems.append(f"audio starts at {start} ms, expected 0 ms")
    expected = mapping.output_duration_ms
    if abs(end - expected) > cfg.av_tolerance_ms:
        problems.append(f"audio ends at {end} ms, expected {expected} ms")
    return problems


def _check_segment_rounding(segment: Segment, rate: Fraction) -> None:
    start = frame_to_ms(segment.output_start_frame, rate)
    end = frame_to_ms(segment.output_end_frame, rate)
    if (start, end) != (segment.output_start_ms, segment.output_end_ms):
        raise _fail("FRAME_MS_MISMATCH", "output ms do not match the output frame numbers")
    # One frame from rounding both boundaries, plus 1 ms from rounding them to ms.
    limit = ceil(1000 / rate) + 1
    if abs(segment.source_end_ms - segment.planned_source_end_ms) > limit:
        raise _fail("CUT_NOT_ACCURATE", "a segment ends more than one frame from the plan")


def _require_ms(value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"times are integer milliseconds, got {type(value).__name__}")
