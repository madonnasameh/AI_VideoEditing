"""Source <-> output time map: the only place that converts between lecture time and edited video time.

Within a segment, ``source_ms - output_ms`` is constant, so every lookup is one integer addition. Points and
intervals behave differently at a cut, because ranges are half-open (decision 0016): convert a range with
:meth:`TimeMapping.map_interval`, or many ranges with :meth:`TimeMapping.remap_intervals`, never by converting
its two ends.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from fractions import Fraction
from itertools import pairwise
from math import ceil, floor
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, ValidationError, model_validator

from backend.core.cache import content_sha256
from backend.services.media.derive_models import Sha256
from backend.services.media.models import Rational
from backend.services.render.config import TimeMapConfig
from backend.services.render.errors import (
    EditPlanInvalid,
    PlanIssue,
    SegmentDrift,
    TimeMapInvalid,
    TimeMapMismatch,
)
from backend.services.render.models import EditPlan, Ms, SafeId, VideoId, _fail, _Strict
from backend.services.render.timing import Run, frame_to_ms, merge_touching_clips, ms_to_frame

OutputMs = Annotated[int, Field(strict=True, ge=0)]
FrameNumber = Annotated[int, Field(strict=True, ge=0)]


@dataclass(frozen=True, slots=True)
class OutputInterval:
    """One half-open piece of the output, in ms, and the index of its segment."""

    start_ms: int
    end_ms: int
    segment_index: int


class RangeStatus(StrEnum):
    """What the edit plan did to a source range."""

    KEPT = "kept"  # the plan keeps all of it; rounding to a frame can still trim under one frame
    CUT = "cut"  # the plan removes a part of it
    REMOVED = "removed"  # nothing of it is in the output


@dataclass(frozen=True, slots=True)
class RemappedInterval:
    """One source range and where it went. ``pieces`` is empty exactly when it was removed."""

    source_start_ms: int
    source_end_ms: int
    pieces: tuple[OutputInterval, ...]
    status: RangeStatus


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

    def remap_intervals(self, intervals: Iterable[tuple[int, int]]) -> list[RemappedInterval]:
        """Convert many half-open source ranges, such as the words of a transcript.

        Times measured in ``audio.wav`` or the proxy are not source times. Convert them first, with
        ``MediaHandle.wav_ms_to_source_ms`` or ``MediaHandle.proxy_ms_to_source_ms``.

        Args:
            intervals: ``(start_ms, end_ms)`` pairs, in any order. They may overlap.
        Returns:
            One result for each input, in the same order, including the ranges that were removed.
        Raises:
            TypeError: If a time is not an integer. The message gives the position in ``intervals``, from 0.
            ValueError: If a range is empty or reversed, with the same position.
        """
        results = []
        for position, interval in enumerate(intervals):
            try:
                start_ms, end_ms = interval
                pieces = tuple(self.map_interval(start_ms, end_ms))
            except (TypeError, ValueError) as exc:
                raise type(exc)(f"intervals[{position}]: {exc}") from exc
            status = self._range_status(start_ms, end_ms, pieces)
            results.append(RemappedInterval(start_ms, end_ms, pieces, status))
        return results

    def _range_status(
        self, start_ms: int, end_ms: int, pieces: Sequence[OutputInterval]
    ) -> RangeStatus:
        if not pieces:
            return RangeStatus.REMOVED
        # Compared with the plan, not with the length of the pieces: the last word before a cut can lose a
        # few ms because the output ends on a whole frame, although nobody cut it.
        planned_ms = sum(
            max(0, min(end_ms, s.planned_source_end_ms) - max(start_ms, s.source_start_ms))
            for s in self.segments
        )
        return RangeStatus.KEPT if planned_ms == end_ms - start_ms else RangeStatus.CUT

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
    Raises:
        EditPlanInvalid: If a clip is so short that it gets no frame, with every such clip.
    """
    rate = Fraction(frame_rate)
    segments: list[Segment] = []
    issues: list[PlanIssue] = []
    planned_ms = 0
    first_frame = 0
    for run in merge_touching_clips(plan):
        planned_ms += run.end_ms - run.start_ms
        end_frame = ms_to_frame(planned_ms, rate)
        if end_frame == first_frame:
            issues.append(_no_frame_issue(plan, run, frame_rate))
            continue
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
    if issues:
        raise EditPlanInvalid(issues)
    return TimeMapping(
        frame_rate=frame_rate, output_duration_ms=segments[-1].output_end_ms, segments=segments
    )


def _no_frame_issue(plan: EditPlan, run: Run, frame_rate: str) -> PlanIssue:
    clip_id = run.clip_ids[0]
    index = next(n for n, clip in enumerate(plan.clips) if clip.id == clip_id)
    message = (
        f"clip '{clip_id}' is {run.end_ms - run.start_ms} ms long, "
        f"too short to get a frame at {frame_rate} fps"
    )
    return PlanIssue("CLIP_WITHOUT_FRAME", message, clip_id, index)


def measure_drift(mapping: TimeMapping, measured: MeasuredOutput) -> list[SegmentDrift]:
    """Measure how far the first and last frame of each segment are from their planned time.

    Args:
        mapping: The mapping that the renderer was given.
        measured: Timestamps read from the rendered file.
    Returns:
        One entry per segment, in output order.
    """
    rate = Fraction(mapping.frame_rate)
    return [
        SegmentDrift(
            segment_index=index,
            first_frame_ms=_drift_ms(measured, segment.output_start_frame, rate),
            last_frame_ms=_drift_ms(measured, segment.output_end_frame - 1, rate),
        )
        for index, segment in enumerate(mapping.segments)
    ]


def check_render(mapping: TimeMapping, measured: MeasuredOutput, cfg: TimeMapConfig) -> RenderCheck:
    """Compare a planned mapping with the timestamps of the rendered file.

    Timestamps cannot show which source material a frame holds. That the right material is cut is proved by
    ``tests/render/test_render.py``, which reads frame numbers and beeps from real renders (decision 0023).

    Args:
        mapping: The mapping that the renderer was given.
        measured: Timestamps read from the rendered file.
        cfg: Tolerances.
    Returns:
        The evidence to store in the artifact.
    Raises:
        TimeMapMismatch: If the file differs from the plan, with the drift of each segment. The map is never
            adjusted to fit the file.
    """
    rate = Fraction(mapping.frame_rate)
    frames = range(len(measured.frame_pts))
    errors = [ceil(abs(_frame_error_ms(measured, frame, rate))) for frame in frames]
    worst_ms = max(errors, default=0)
    problems = _frame_problems(mapping, errors, cfg) + _audio_problems(mapping, measured, cfg)
    if problems:
        raise TimeMapMismatch(problems, measure_drift(mapping, measured))
    return RenderCheck(
        frames_measured=len(errors),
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


def load_time_map(path: Path, *, output_sha256: str) -> TimeMap:
    """Read a stored time map and check that it belongs to a video.

    Args:
        path: The ``<name>.time_map.json`` file beside the video.
        output_sha256: SHA-256 of the video, as recorded in its ``render_report``.
    Returns:
        The validated time map.
    Raises:
        FileNotFoundError: If there is no such file.
        TimeMapInvalid: If the file is not valid JSON or breaks the schema.
        TimeMapMismatch: If the map describes a different video.
    """
    try:
        time_map = TimeMap.model_validate_json(path.read_bytes())
    except ValidationError as exc:
        raise TimeMapInvalid(f"{path.name} is not a valid time map: {exc}") from exc
    time_map.require_output(output_sha256)
    return time_map


def _frame_error_ms(measured: MeasuredOutput, frame: int, rate: Fraction) -> Fraction:
    """Real time minus planned time of one output frame. Exact."""
    return (measured.frame_pts[frame] * measured.time_base - frame / rate) * 1000


def _drift_ms(measured: MeasuredOutput, frame: int, rate: Fraction) -> int | None:
    if frame >= len(measured.frame_pts):
        return None
    error = _frame_error_ms(measured, frame, rate)
    # Away from 0, so that a small drift is never reported as none.
    return ceil(error) if error > 0 else floor(error)


def _frame_problems(
    mapping: TimeMapping, errors_ms: Sequence[int], cfg: TimeMapConfig
) -> list[str]:
    expected = mapping.segments[-1].output_end_frame
    problems = []
    if len(errors_ms) != expected:
        problems.append(f"the output has {len(errors_ms)} frames, expected {expected}")
    late = [n for n, error in enumerate(errors_ms) if error > cfg.frame_time_tolerance_ms]
    if late:
        index = bisect_right(mapping.segments, late[0], key=lambda s: s.output_end_frame)
        where = f"segment {index}" if index < len(mapping.segments) else "no planned segment"
        problems.append(
            f"a frame is {max(errors_ms)} ms from its expected time; "
            f"the first wrong one is frame {late[0]}, in {where}"
        )
    return problems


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
