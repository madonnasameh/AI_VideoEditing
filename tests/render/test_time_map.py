"""The time map: lookups, invariants on random plans, and the check against a rendered file."""

from __future__ import annotations

import json
import random
from fractions import Fraction
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from backend.core.cache import content_sha256
from backend.services.render.config import TimeMapConfig
from backend.services.render.errors import TimeMapMismatch
from backend.services.render.models import EditPlan
from backend.services.render.time_map import (
    MeasuredOutput,
    OutputInterval,
    TimeMap,
    TimeMapping,
    build_time_map,
    check_render,
    plan_time_mapping,
)

ROOT = Path(__file__).resolve().parents[2]
RATES = ["10/1", "24000/1001", "25/1", "30000/1001", "30/1", "60/1"]
CASES = [(seed, RATES[seed % len(RATES)]) for seed in range(200)]


def make_plan(ranges: list[tuple[int, int]]) -> EditPlan:
    data = json.loads((Path(__file__).parent / "fixtures" / "three_clips.json").read_text("utf-8"))
    data["locked_clip_ids"] = None
    data["clips"] = [
        {"id": f"c{n}", "operation": "keep", "source": {"start_ms": a, "end_ms": b}}
        for n, (a, b) in enumerate(ranges, start=1)
    ]
    return EditPlan.model_validate(data)


def three_clips(rate: str = "30/1") -> TimeMapping:
    return plan_time_mapping(make_plan([(0, 30_000), (45_000, 90_000), (120_000, 150_000)]), rate)


def random_plan(seed: int) -> EditPlan:
    """Valid plans with touching clips (gap 0), cuts shorter than one frame, and long cuts."""
    rng = random.Random(seed)
    position = rng.randint(-50, 5_000)
    ranges = []
    for _ in range(rng.randint(1, 40)):
        end = position + rng.randint(500, 20_000)
        ranges.append((position, end))
        position = end + rng.choice([0, 0, rng.randint(1, 120), rng.randint(121, 60_000)])
    return make_plan(ranges)


# ---- the example and exact cut points ----------------------------------------------------------


def test_removing_30_to_45_seconds():
    mapping = plan_time_mapping(make_plan([(0, 30_000), (45_000, 90_000)]), "30/1")
    ranges = [
        (s.output_start_ms, s.output_end_ms, s.source_start_ms, s.source_end_ms)
        for s in mapping.segments
    ]
    assert ranges == [(0, 30_000, 0, 30_000), (30_000, 75_000, 45_000, 90_000)]


def test_points_at_exact_cuts():
    mapping = three_clips()
    assert mapping.source_to_output(29_999) == 29_999
    assert mapping.source_to_output(30_000) is None  # first removed instant
    assert mapping.source_to_output(44_999) is None
    assert mapping.source_to_output(45_000) == 30_000  # first kept instant
    assert mapping.source_to_output(150_000) is None
    assert mapping.source_to_output(-1) is None
    assert mapping.output_to_source(29_999) == 29_999
    assert mapping.output_to_source(30_000) == 45_000  # a join belongs to the later segment


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        (1_000, 2_000, [(1_000, 2_000, 0)]),
        (29_500, 30_000, [(29_500, 30_000, 0)]),  # ends exactly at the cut
        (45_000, 45_400, [(30_000, 30_400, 1)]),  # starts exactly after the cut
        (30_000, 45_000, []),  # exactly the removed part
        (29_000, 46_000, [(29_000, 30_000, 0), (30_000, 31_000, 1)]),  # spans the cut
        (20_000, 130_000, [(20_000, 30_000, 0), (30_000, 75_000, 1), (75_000, 85_000, 2)]),
    ],
)
def test_map_interval(start: int, end: int, expected: list[tuple[int, int, int]]):
    assert three_clips().map_interval(start, end) == [OutputInterval(*e) for e in expected]


def test_removed_word_after_a_cut_never_appears():
    """At 29.97 fps the second segment's last frame runs 11 ms past the plan's end."""
    mapping = three_clips("30000/1001")
    segment = mapping.segments[1]
    assert (segment.source_end_ms, segment.planned_source_end_ms) == (90_011, 90_000)
    assert mapping.source_to_output(90_000) is None
    assert mapping.map_interval(90_000, 90_400) == []
    assert mapping.output_to_source(75_007) == 90_010  # still answers for what is on screen


def test_gate_1_values():
    mapping = three_clips("30000/1001")
    assert [s.output_end_frame for s in mapping.segments] == [899, 2248, 3147]
    assert mapping.output_duration_ms == 105_005
    assert mapping.source_to_output(35_000) is None
    assert mapping.output_to_source(30_000) == 45_003


def test_touching_clips_are_one_segment():
    split = plan_time_mapping(make_plan([(0, 10_010), (10_010, 30_000), (45_000, 90_000)]), "25/1")
    whole = plan_time_mapping(make_plan([(0, 30_000), (45_000, 90_000)]), "25/1")
    assert [s.clip_ids for s in split.segments] == [["c1", "c2"], ["c3"]]
    assert split.map_interval(9_000, 11_000) == [OutputInterval(9_000, 11_000, 0)]
    assert [s.offset_ms for s in split.segments] == [s.offset_ms for s in whole.segments]


@pytest.mark.parametrize("bad", [1.0, "1", True, None])
def test_only_integer_ms_are_accepted(bad: Any):
    mapping = three_clips()
    for call in (mapping.source_to_output, mapping.output_to_source):
        with pytest.raises(TypeError):
            call(bad)
    with pytest.raises(TypeError):
        mapping.map_interval(0, bad)


def test_out_of_range_and_empty_requests_fail():
    mapping = three_clips()
    for outside in (-1, mapping.output_duration_ms):
        with pytest.raises(ValueError, match="outside the output"):
            mapping.output_to_source(outside)
    with pytest.raises(ValueError, match="empty source range"):
        mapping.map_interval(5, 5)


# ---- invariants on random valid plans ----------------------------------------------------------


@pytest.mark.parametrize(("seed", "rate"), CASES)
def test_output_is_contiguous_and_has_the_planned_length(seed: int, rate: str):
    plan = random_plan(seed)
    mapping = plan_time_mapping(plan, rate)
    segments = mapping.segments
    assert segments[0].output_start_ms == 0
    assert all(a.output_end_ms == b.output_start_ms for a, b in pairwise(segments))
    assert sum(s.output_end_ms - s.output_start_ms for s in segments) == mapping.output_duration_ms
    half_frame_ms = 500 / Fraction(rate)
    error = abs(mapping.output_duration_ms - plan.planned_duration_ms)
    assert error <= half_frame_ms + Fraction(1, 2)
    assert error <= 50  # NFR-2


@pytest.mark.parametrize(("seed", "rate"), CASES)
def test_round_trips_are_exact(seed: int, rate: str):
    mapping = plan_time_mapping(random_plan(seed), rate)
    rng = random.Random(seed)
    for segment in mapping.segments:
        first, last = segment.source_start_ms, segment.kept_end_ms - 1
        for source in {first, last, rng.randint(first, last)}:
            output = mapping.source_to_output(source)
            assert output is not None
            assert mapping.output_to_source(output) == source
        for output in {segment.output_start_ms, segment.output_end_ms - 1}:
            source = mapping.output_to_source(output)
            # No way back only where the last frame shows material after the planned end.
            back = mapping.source_to_output(source)
            assert back == output or source >= segment.planned_source_end_ms


@pytest.mark.parametrize(("seed", "rate"), CASES)
def test_source_to_output_is_increasing_and_agrees_with_map_interval(seed: int, rate: str):
    mapping = plan_time_mapping(random_plan(seed), rate)
    rng = random.Random(seed)
    end = mapping.segments[-1].planned_source_end_ms
    times = sorted({rng.randint(-100, end + 100) for _ in range(200)})
    outputs = [(t, mapping.source_to_output(t)) for t in times]
    kept = [o for _, o in outputs if o is not None]
    assert kept == sorted(set(kept))
    for time, output in outputs:
        pieces = mapping.map_interval(time, time + 1)
        assert [p.start_ms for p in pieces] == ([] if output is None else [output])


@pytest.mark.parametrize(("seed", "rate"), CASES)
def test_every_cut_is_within_one_frame_of_the_plan(seed: int, rate: str):
    for segment in plan_time_mapping(random_plan(seed), rate).segments:
        error = abs(segment.source_end_ms - segment.planned_source_end_ms)
        assert error <= 1000 / Fraction(rate) + 1


# ---- comparison with the rendered file ---------------------------------------------------------


def perfect(mapping: TimeMapping, **changes: Any) -> MeasuredOutput:
    rate = Fraction(mapping.frame_rate)
    values: dict[str, Any] = {
        "frame_pts": [n * rate.denominator for n in range(mapping.segments[-1].output_end_frame)],
        "time_base": Fraction(1, rate.numerator),
        "audio_start_ms": 0,
        "audio_end_ms": mapping.output_duration_ms + 21,
    }
    return MeasuredOutput(**(values | changes))


def test_matching_render_passes():
    mapping = three_clips("30000/1001")
    check = check_render(mapping, perfect(mapping), TimeMapConfig())
    assert (check.frames_measured, check.max_frame_error_ms) == (3147, 0)


def test_wrong_renders_are_rejected():
    mapping = three_clips("30000/1001")
    pts = list(perfect(mapping).frame_pts)
    late = [*pts[:1000], *(p + 1001 for p in pts[1000:])]
    cases = [
        ({"frame_pts": pts[:-1]}, "has 3146 frames, expected 3147"),
        ({"frame_pts": late}, "a frame is 34 ms from its expected time"),
        ({"audio_start_ms": 41}, "audio starts at 41 ms"),
        ({"audio_end_ms": 104_900}, "audio ends at 104900 ms"),
    ]
    for changes, message in cases:
        with pytest.raises(TimeMapMismatch, match=message):
            check_render(mapping, perfect(mapping, **changes), TimeMapConfig())


# ---- the artifact ------------------------------------------------------------------------------


def make_artifact() -> tuple[EditPlan, TimeMap]:
    plan = make_plan([(0, 30_000), (45_000, 90_000), (120_000, 150_000)])
    mapping = plan_time_mapping(plan, "30000/1001")
    check = check_render(mapping, perfect(mapping), TimeMapConfig())
    return plan, build_time_map(plan, mapping, check, "c" * 64)


def test_artifact_survives_json_and_names_its_files():
    plan, artifact = make_artifact()
    again = TimeMap.model_validate_json(artifact.model_dump_json())
    assert again == artifact
    assert again.edit_plan_sha256 == content_sha256(plan.model_dump(mode="json"))
    again.require_output("c" * 64)
    with pytest.raises(TimeMapMismatch):
        again.require_output("d" * 64)


@pytest.mark.parametrize(
    ("segment", "changes", "code"),
    [
        (1, {"output_start_ms": 29_998, "source_start_ms": 45_001}, "FRAME_MS_MISMATCH"),
        (1, {"output_start_frame": 900}, "OUTPUT_NOT_CONTIGUOUS"),
        (1, {"source_start_ms": 45_001}, "SEGMENT_LENGTH_MISMATCH"),
        (1, {"planned_source_end_ms": 91_000}, "CUT_NOT_ACCURATE"),
        (1, {"source_start_ms": 20_000, "source_end_ms": 65_011}, "SOURCE_NOT_MONOTONIC"),
    ],
)
def test_broken_maps_cannot_be_loaded(segment: int, changes: dict[str, int], code: str):
    data = make_artifact()[1].model_dump(mode="json")
    data["segments"][segment].update(changes)
    with pytest.raises(ValidationError) as caught:
        TimeMap.model_validate(data)
    assert caught.value.errors()[0]["type"] == code


def test_wrong_duration_cannot_be_loaded():
    data = make_artifact()[1].model_dump(mode="json") | {"output_duration_ms": 105_000}
    with pytest.raises(ValidationError, match="end of the last segment"):
        TimeMap.model_validate(data)


def test_committed_schema_matches_the_model():
    path = ROOT / "schemas" / "artifacts" / "time_map.schema.json"
    assert json.loads(path.read_text("utf-8")) == TimeMap.model_json_schema()
