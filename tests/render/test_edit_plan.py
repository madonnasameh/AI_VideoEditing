"""The edit plan schema and its rules (EDL-1 to EDL-8). No media files are needed."""

from __future__ import annotations

import ast
import copy
import json
import random
from collections import Counter
from collections.abc import Callable
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from backend.core.artifact_registry import get_model
from backend.core.artifact_store import ArtifactStore
from backend.core.errors import ArtifactValidationError
from backend.services.media.models import (
    ContainerClass,
    ProbeReport,
    VideoPacketScan,
    VideoStreamInfo,
)
from backend.services.render import models, plan_rules, validate
from backend.services.render.config import EditPlanConfig
from backend.services.render.errors import EditPlanInvalid
from backend.services.render.models import Clip, EditPlan, TimeRange
from backend.services.render.validate import check_against_source, parse_edit_plan, validate_edl

FIXTURES = Path(__file__).parent / "fixtures"
SCHEMA = Path(__file__).resolve().parents[2] / "schemas" / "artifacts" / "edit_plan.schema.json"
VIDEO_END_MS = 155_000
CONTAINER_MS = 160_500  # longer than the video, as when the audio runs on

Plan = dict[str, Any]
Change = Callable[[Plan], object]


def load(name: str) -> Plan:
    return json.loads((FIXTURES / f"{name}.json").read_text("utf-8"))


def changed(change: Change) -> Plan:
    plan = copy.deepcopy(load("three_clips"))
    change(plan)
    return plan


def make_report(plan: Plan, **stream: Any) -> ProbeReport:
    values: dict[str, Any] = {
        "index": 0,
        "codec": "h264",
        "width": 640,
        "height": 360,
        "time_base": "1/90000",
        "start_time_ms": 0,
        "duration_ms": VIDEO_END_MS,
        "packet_scan": VideoPacketScan(packets_read=1, end_time_ms=VIDEO_END_MS),
    }
    return ProbeReport(
        source_id=plan["source_id"],
        file_name="lecture.mp4",
        sha256=plan["source_sha256"],
        size_bytes=1,
        duration_ms=CONTAINER_MS,
        container="mov,mp4",
        container_class=ContainerClass.ISOBMFF,
        video_streams=[VideoStreamInfo(**(values | stream))],
        audio_streams=[],
        selected_video_index=0,
    )


def parse_codes(plan: Plan) -> list[str]:
    with pytest.raises(EditPlanInvalid) as caught:
        parse_edit_plan(plan)
    return [issue.code for issue in caught.value.issues]


def source_codes(plan: Plan, report: ProbeReport) -> list[str]:
    with pytest.raises(EditPlanInvalid) as caught:
        check_against_source(parse_edit_plan(plan), report, EditPlanConfig())
    return [issue.code for issue in caught.value.issues]


def test_three_clip_example_is_valid():
    data = load("three_clips")
    plan = parse_edit_plan(data)
    check_against_source(plan, make_report(data), EditPlanConfig())
    assert plan.planned_duration_ms == 105_000


def test_one_clip_is_enough():
    data = changed(lambda p: p.update(clips=p["clips"][1:2]))
    plan = parse_edit_plan(data)
    assert validate_edl(plan, make_report(data)) == []
    assert plan.planned_duration_ms == 45_000


def test_overlap_example_names_both_clips():
    with pytest.raises(EditPlanInvalid) as caught:
        parse_edit_plan(load("invalid_overlap"))
    (issue,) = caught.value.issues
    assert (issue.code, issue.clip_id) == ("CLIPS_OVERLAP", "c2")
    assert issue.message == "clips 'c1' and 'c2' overlap by 2000 ms, from 28000 ms"


def test_past_end_example_uses_the_video_not_the_container():
    data = load("invalid_past_end")
    with pytest.raises(EditPlanInvalid) as caught:
        check_against_source(parse_edit_plan(data), make_report(data), EditPlanConfig())
    (issue,) = caught.value.issues
    assert issue.code == "CLIP_PAST_SOURCE_END"
    assert issue.message == "clip 'c3' ends at 155001 ms but the video ends at 155000 ms"


# ---- half-open intervals and ordering (decision 0016) ------------------------------------------


def test_touching_clips_are_allowed():
    plan = parse_edit_plan(changed(lambda p: p["clips"][0]["source"].update(end_ms=45_000)))
    assert plan.planned_duration_ms == 120_000


def test_clip_may_end_exactly_where_the_video_ends():
    data = changed(lambda p: p["clips"][2]["source"].update(end_ms=VIDEO_END_MS))
    check_against_source(parse_edit_plan(data), make_report(data), EditPlanConfig())


def test_one_ms_of_overlap_is_rejected():
    data = changed(lambda p: p["clips"][0]["source"].update(end_ms=45_001))
    assert parse_codes(data) == ["CLIPS_OVERLAP"]


def test_reordered_clips_are_rejected():
    # Both pairs are in the wrong order.
    codes = parse_codes(changed(lambda p: p["clips"].reverse()))
    assert codes == ["CLIPS_NOT_CHRONOLOGICAL"] * 2


# ---- rules that need only the plan -------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda p: p["clips"][0]["source"].update(end_ms=0), "CLIP_RANGE_EMPTY"),
        (lambda p: p["clips"][0].update(speed=1.5), "SPEED_NOT_SUPPORTED"),
        (lambda p: p["clips"][0].update(fade_in_ms=20_000, fade_out_ms=10_001), "FADES_TOO_LONG"),
        (lambda p: p["clips"][2].update(id="c1"), "DUPLICATE_CLIP_ID"),
        (lambda p: p.update(locked_clip_ids=["c9"]), "UNKNOWN_LOCKED_CLIP"),
        (lambda p: p.update(captions=[]), "RESERVED_FIELD_USED"),
        (lambda p: p.update(overlays={"slide": 1}), "RESERVED_FIELD_USED"),
        (lambda p: p.update(audio={"lufs": -16}), "RESERVED_FIELD_USED"),
        (lambda p: p.update(version=2), "PARENT_MISMATCH"),
        (lambda p: p.update(parent_plan_id="other"), "PARENT_MISMATCH"),
        (lambda p: p.update(version=2, parent_plan_id=p["plan_id"]), "PARENT_MISMATCH"),
        (lambda p: p["clips"][0]["source"].update(start_pts=0), "PTS_WITHOUT_TIME_BASE"),
        (lambda p: p.update(clips=[]), "SCHEMA_INVALID"),
        (lambda p: p.pop("source_sha256"), "SCHEMA_INVALID"),
        (lambda p: p.pop("source_id"), "SCHEMA_INVALID"),
        (lambda p: p.update(schema_version=3), "SCHEMA_INVALID"),
        (lambda p: p.update(subtitles=None), "SCHEMA_INVALID"),
        (lambda p: p["clips"][0].update(operation="cut"), "SCHEMA_INVALID"),
        (lambda p: p["clips"][0]["source"].update(end_ms=30_000.0), "SCHEMA_INVALID"),
        (lambda p: p["clips"][0]["source"].update(end_ms="30000"), "SCHEMA_INVALID"),
    ],
)
def test_plan_rules(change: Change, code: str):
    assert parse_codes(changed(change)) == [code]


def test_errors_name_the_clip_and_the_reserved_field():
    with pytest.raises(EditPlanInvalid, match="clip 'c1': speed 1.5 is not supported"):
        parse_edit_plan(changed(lambda p: p["clips"][0].update(speed=1.5)))
    with pytest.raises(EditPlanInvalid, match="'captions' is reserved"):
        parse_edit_plan(changed(lambda p: p.update(captions=[{"text": "x"}])))


def test_fade_is_rejected_only_where_clips_touch():
    parse_edit_plan(changed(lambda p: p["clips"][0].update(fade_out_ms=10)))

    def touch_and_fade(plan: Plan) -> None:
        plan["clips"][0]["source"]["end_ms"] = 45_000
        plan["clips"][0]["fade_out_ms"] = 10

    assert parse_codes(changed(touch_and_fade)) == ["FADE_WITHOUT_CUT"]


# ---- rules that need the source ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("source_id", "vid_" + "f" * 32, "SOURCE_ID_MISMATCH"),
        ("source_sha256", "0" * 64, "SOURCE_FINGERPRINT_MISMATCH"),
    ],
)
def test_plan_for_another_source_reports_only_that(field: str, value: str, code: str):
    report = make_report(load("three_clips"))
    data = load("invalid_past_end") | {field: value}
    assert source_codes(data, report) == [code]


def test_every_clip_problem_is_reported_together():
    data = changed(
        lambda p: (
            p["clips"][0]["source"].update(end_ms=499),
            p["clips"][2]["source"].update(end_ms=VIDEO_END_MS + 1),
        )
    )
    assert source_codes(data, make_report(data)) == ["CLIP_TOO_SHORT", "CLIP_PAST_SOURCE_END"]


def test_limits_follow_the_start_of_the_video_stream():
    data = load("three_clips")
    late = make_report(data, start_time_ms=40)
    assert source_codes(data, late) == ["CLIP_BEFORE_SOURCE_START"]
    early = changed(lambda p: p["clips"][0]["source"].update(start_ms=-40))
    check_against_source(
        parse_edit_plan(early), make_report(early, start_time_ms=-40), EditPlanConfig()
    )


def test_unscanned_video_uses_its_stated_length_or_fails():
    data = load("invalid_past_end")
    assert source_codes(data, make_report(data, packet_scan=None)) == ["CLIP_PAST_SOURCE_END"]
    unknown = make_report(data, packet_scan=None, duration_ms=None)
    assert source_codes(data, unknown) == ["SOURCE_LENGTH_UNKNOWN"]


@pytest.mark.parametrize(
    ("pts", "time_base", "codes"),
    [
        (30_000 * 90, "1/90000", []),
        (30_000 * 90 + 91, "1/90000", []),  # exactly one tick plus 1 ms away
        (30_000 * 90 + 92, "1/90000", ["PTS_MISMATCH"]),
        (30_000 * 90, "1/30000", ["TIME_BASE_MISMATCH"]),
    ],
)
def test_pts_must_agree_with_ms(pts: int, time_base: str, codes: list[str]):
    data = changed(lambda p: p["clips"][0]["source"].update(end_pts=pts, time_base=time_base))
    report = make_report(data)
    if codes:
        assert source_codes(data, report) == codes
    else:
        check_against_source(parse_edit_plan(data), report, EditPlanConfig())


# ---- every problem at once (decision 0018) -----------------------------------------------------


def set_times(plan: Plan, *times: tuple[int, int]) -> None:
    for clip, (start, end) in zip(plan["clips"], times, strict=True):
        clip["source"].update(start_ms=start, end_ms=end)


def found(plan: Plan) -> list[tuple[str, int | None]]:
    issues = validate_edl(plan, make_report(load("three_clips")))
    return [(issue.code, issue.clip_index) for issue in issues]


def test_valid_plan_has_no_issues():
    assert found(load("three_clips")) == []
    assert (
        validate_edl(parse_edit_plan(load("three_clips")), make_report(load("three_clips"))) == []
    )


def test_plan_clip_and_source_problems_are_listed_together():
    def break_everything(plan: Plan) -> None:
        set_times(plan, (0, 46_000), (45_000, 45_100), (120_000, VIDEO_END_MS + 1))
        plan["clips"][0].update(speed=1.5, fade_in_ms=50_000)
        plan["clips"][2]["id"] = "c1"
        plan.update(version=2, locked_clip_ids=["c9"])

    expected = [
        ("PARENT_MISMATCH", None),
        ("UNKNOWN_LOCKED_CLIP", None),
        ("SPEED_NOT_SUPPORTED", 0),
        ("FADES_TOO_LONG", 0),
        ("CLIPS_OVERLAP", 1),
        ("CLIP_TOO_SHORT", 1),
        ("DUPLICATE_CLIP_ID", 2),
        ("CLIP_PAST_SOURCE_END", 2),
    ]
    assert found(changed(break_everything)) == expected
    assert found(changed(break_everything)) == expected


def test_clip_inside_a_long_earlier_clip_is_found():
    times = (0, 100_000), (10_000, 20_000), (50_000, 60_000)
    plan = changed(lambda p: set_times(p, *times))
    assert found(plan) == [("CLIPS_OVERLAP", 1), ("CLIPS_OVERLAP", 2)]


def test_misplaced_clip_does_not_hide_or_invent_an_overlap():
    hidden = changed(lambda p: set_times(p, (120_000, 150_000), (0, 30_000), (10_000, 20_000)))
    assert found(hidden) == [("CLIPS_NOT_CHRONOLOGICAL", 1), ("CLIPS_OVERLAP", 2)]
    no_overlap = changed(lambda p: set_times(p, (120_000, 150_000), (0, 30_000), (45_000, 90_000)))
    assert found(no_overlap) == [("CLIPS_NOT_CHRONOLOGICAL", 1)]


def test_empty_clip_is_reported_once():
    plan = changed(lambda p: set_times(p, (0, 30_000), (20_000, 20_000), (120_000, 150_000)))
    plan["clips"][1]["fade_in_ms"] = 10
    assert found(plan) == [("CLIP_RANGE_EMPTY", 1)]


def test_wrong_types_are_all_reported_but_hide_the_rules():
    def change(plan: Plan) -> None:
        plan.pop("plan_id")
        plan["clips"][0]["speed"] = 1.5
        plan["clips"][1]["source"]["end_ms"] = "90000"
        plan["clips"][2]["fade_in_ms"] = -1

    assert found(changed(change)) == [
        ("SCHEMA_INVALID", None),
        ("SCHEMA_INVALID", 1),
        ("SCHEMA_INVALID", 2),
    ]


def test_another_source_still_reports_plan_rules():
    plan = load("invalid_overlap") | {"source_sha256": "0" * 64}
    plan["clips"][2]["source"]["end_ms"] = VIDEO_END_MS + 1
    assert found(plan) == [("SOURCE_FINGERPRINT_MISMATCH", None), ("CLIPS_OVERLAP", 1)]


def test_plan_changed_without_validation_is_still_checked():
    plan = parse_edit_plan(load("three_clips"))
    broken = plan.model_copy(update={"clips": plan.clips[::-1]})
    codes = [issue.code for issue in validate_edl(broken, make_report(load("three_clips")))]
    assert codes == ["CLIPS_NOT_CHRONOLOGICAL"] * 2


def test_model_itself_refuses_a_broken_rule_and_names_them_all():
    data = changed(lambda p: (p["clips"].reverse(), p.update(version=2)))
    with pytest.raises(ValidationError, match="PARENT_MISMATCH.*CLIPS_NOT_CHRONOLOGICAL"):
        EditPlan.model_validate(data)


def test_version_1_plan_is_rejected():
    data = load("three_clips")
    for name in ("schema_version", "plan_id", "created_by"):
        del data[name]
    assert parse_codes(data) == ["SCHEMA_INVALID", "SCHEMA_INVALID"]


# ---- every code, and random plans --------------------------------------------------------------

# The smallest change to the valid example that gives each code, and changes to the video stream.
ONE_CASE_PER_CODE: dict[str, tuple[Change, dict[str, Any]]] = {
    "SCHEMA_INVALID": (lambda p: p.update(clips=[]), {}),
    "RESERVED_FIELD_USED": (lambda p: p.update(captions=[]), {}),
    "PARENT_MISMATCH": (lambda p: p.update(version=2), {}),
    "DUPLICATE_CLIP_ID": (lambda p: p["clips"][2].update(id="c1"), {}),
    "UNKNOWN_LOCKED_CLIP": (lambda p: p.update(locked_clip_ids=["c9"]), {}),
    "CLIP_RANGE_EMPTY": (lambda p: p["clips"][0]["source"].update(end_ms=0), {}),
    "SPEED_NOT_SUPPORTED": (lambda p: p["clips"][0].update(speed=1.5), {}),
    "FADES_TOO_LONG": (lambda p: p["clips"][0].update(fade_in_ms=30_001), {}),
    "PTS_WITHOUT_TIME_BASE": (lambda p: p["clips"][0]["source"].update(start_pts=0), {}),
    "CLIPS_NOT_CHRONOLOGICAL": (lambda p: p["clips"].insert(0, p["clips"].pop(1)), {}),
    "CLIPS_OVERLAP": (lambda p: p["clips"][0]["source"].update(end_ms=45_001), {}),
    "FADE_WITHOUT_CUT": (
        lambda p: (
            p["clips"][0]["source"].update(end_ms=45_000),
            p["clips"][1].update(fade_in_ms=1),
        ),
        {},
    ),
    "SOURCE_ID_MISMATCH": (lambda p: p.update(source_id="vid_" + "f" * 32), {}),
    "SOURCE_FINGERPRINT_MISMATCH": (lambda p: p.update(source_sha256="0" * 64), {}),
    "SOURCE_LENGTH_UNKNOWN": (lambda p: None, {"packet_scan": None, "duration_ms": None}),
    "CLIP_BEFORE_SOURCE_START": (lambda p: None, {"start_time_ms": 1}),
    "CLIP_PAST_SOURCE_END": (
        lambda p: p["clips"][2]["source"].update(end_ms=VIDEO_END_MS + 1),
        {},
    ),
    "CLIP_TOO_SHORT": (lambda p: p["clips"][0]["source"].update(end_ms=499), {}),
    "TIME_BASE_MISMATCH": (lambda p: p["clips"][0]["source"].update(time_base="1/30000"), {}),
    "PTS_MISMATCH": (
        lambda p: p["clips"][0]["source"].update(start_pts=900, time_base="1/90000"),
        {},
    ),
}


def codes_in_the_validator() -> set[str]:
    """Every code written as text in ``PlanIssue(...)`` or ``_fail(...)`` in the validator's modules."""
    calls = [
        node
        for module in (models, plan_rules, validate)
        for node in ast.walk(ast.parse(Path(module.__file__).read_text("utf-8")))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.args
    ]
    return {
        call.args[0].value
        for call in calls
        if call.func.id in ("PlanIssue", "_fail") and isinstance(call.args[0], ast.Constant)
    }


@pytest.mark.parametrize("code", ONE_CASE_PER_CODE)
def test_each_code_is_reported_alone(code: str):
    change, stream = ONE_CASE_PER_CODE[code]
    issues = validate_edl(changed(change), make_report(load("three_clips"), **stream))
    assert [issue.code for issue in issues] == [code]


def test_no_code_is_missing_from_the_cases():
    """Fails when a rule gets a new code without a case above."""
    assert codes_in_the_validator() == ONE_CASE_PER_CODE.keys()


def test_random_ranges_are_judged_like_a_list_of_every_ms():
    """Short ranges, so that valid, touching, empty, overlapping and misplaced clips are all common."""
    example = load("three_clips") | {"locked_clip_ids": None}
    report = make_report(example)
    rng = random.Random(0)
    seen: Counter[str] = Counter()
    for _ in range(3_000):
        starts = [rng.randint(0, 20) for _ in range(rng.randint(1, 4))]
        if rng.random() < 0.5:
            starts.sort()  # otherwise few plans would be valid
        ranges = [(start, start + rng.randint(0, 6)) for start in starts]
        clips = [
            {"id": f"c{n}", "operation": "keep", "source": {"start_ms": a, "end_ms": b}}
            for n, (a, b) in enumerate(ranges)
        ]
        kept = [(a, b) for a, b in ranges if a < b]
        uses = Counter(ms for a, b in kept for ms in range(a, b))
        expected = set()
        if len(kept) < len(ranges):
            expected.add("CLIP_RANGE_EMPTY")
        if any(count > 1 for count in uses.values()):
            expected.add("CLIPS_OVERLAP")
        if any(b[0] < a[0] for a, b in pairwise(kept)):
            expected.add("CLIPS_NOT_CHRONOLOGICAL")
        issues = validate_edl(example | {"clips": clips}, report, EditPlanConfig(min_clip_ms=1))
        assert {issue.code for issue in issues} == expected, ranges
        seen.update(expected or {"valid"})
    assert len(seen) == 4
    assert min(seen.values()) > 100  # the test would prove little if one outcome were rare


# ---- the artifact ------------------------------------------------------------------------------


def test_store_uses_the_registered_model(tmp_path: Path):
    assert get_model("edit_plan") is EditPlan
    store = ArtifactStore(tmp_path)
    store.write("p1", "planning", "edit_plan", load("three_clips"))
    record = store.read("p1", "planning", "edit_plan")
    assert record.data == parse_edit_plan(load("three_clips"))
    with pytest.raises(ArtifactValidationError, match="CLIPS_OVERLAP"):
        store.write("p1", "planning", "edit_plan", load("invalid_overlap"))


def test_every_field_is_described():
    schema = EditPlan.model_json_schema()
    for model in (schema, schema["$defs"]["Clip"], schema["$defs"]["TimeRange"]):
        for name, field in model["properties"].items():
            assert field.get("description"), f"{model['title']}.{name}"


def test_committed_schema_matches_the_model():
    assert json.loads(SCHEMA.read_text("utf-8")) == EditPlan.model_json_schema()


@pytest.mark.parametrize(
    ("model", "required", "optional"),
    [
        (
            EditPlan,
            {"source_id", "source_sha256", "version", "status", "target_duration_ms", "clips"},
            {"locked_clip_ids"},
        ),
        (Clip, {"id", "source", "operation"}, {"fade_in_ms", "fade_out_ms", "speed"}),
        (TimeRange, {"start_ms", "end_ms"}, {"start_pts", "end_pts", "time_base"}),
    ],
)
def test_version_1_fields_are_kept(model: type[BaseModel], required: set[str], optional: set[str]):
    """Version 2 only added fields, so names that other phases already use must stay."""
    fields = model.model_fields
    assert required | optional <= fields.keys()
    assert all(fields[name].is_required() for name in required)
    assert not any(fields[name].is_required() for name in optional)
