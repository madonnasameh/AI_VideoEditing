"""The edit plan schema and its rules (EDL-1 to EDL-8). No media files are needed."""

from __future__ import annotations

import copy
import json
import sys
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from backend.core.artifact_store import ArtifactStore
from backend.services.media.models import (
    ContainerClass,
    ProbeReport,
    VideoPacketScan,
    VideoStreamInfo,
)
from backend.services.render.config import EditPlanConfig
from backend.services.render.errors import EditPlanInvalid
from backend.services.render.models import EditPlan
from backend.services.render.validate import check_against_source, parse_edit_plan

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
    assert parse_codes(changed(lambda p: p["clips"].reverse())) == ["CLIPS_NOT_CHRONOLOGICAL"]


# ---- rules that need only the plan -------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda p: p["clips"][0]["source"].update(end_ms=0), "CLIP_RANGE_EMPTY"),
        (lambda p: p["clips"][0].update(speed=1.5), "SPEED_NOT_SUPPORTED"),
        (lambda p: p["clips"][0].update(fade_in_ms=20_000, fade_out_ms=10_001), "FADES_TOO_LONG"),
        (lambda p: p["clips"][1].update(id="c1"), "DUPLICATE_CLIP_ID"),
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


# ---- the artifact ------------------------------------------------------------------------------


def test_store_round_trip_keeps_the_plan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    module = types.ModuleType("backend.core.artifact_models")
    module.ARTIFACT_MODELS = {"edit_plan": EditPlan}  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "backend.core.artifact_models", module)
    store = ArtifactStore(tmp_path)
    store.write("p1", "planning", "edit_plan", load("three_clips"))
    record = store.read("p1", "planning", "edit_plan")
    assert record.data == parse_edit_plan(load("three_clips"))


def test_every_field_is_described():
    schema = EditPlan.model_json_schema()
    for model in (schema, schema["$defs"]["Clip"], schema["$defs"]["TimeRange"]):
        for name, field in model["properties"].items():
            assert field.get("description"), f"{model['title']}.{name}"


def test_official_fields_are_kept_and_additions_are_known():
    """Version 2 only adds to the format on ``main``. Holds before and after the schema is regenerated."""
    official = json.loads(SCHEMA.read_text("utf-8"))
    ours = EditPlan.model_json_schema()
    added = {"schema_version", "plan_id", "parent_plan_id", "created_by"}
    added |= {"captions", "overlays", "audio"}
    cases = [
        (official, ours, added, {"plan_id", "created_by"}),
        (official["$defs"]["Clip"], ours["$defs"]["Clip"], {"teaching_unit_id", "reason"}, set()),
        (official["$defs"]["TimeRange"], ours["$defs"]["TimeRange"], set(), set()),
    ]
    for old, new, may_add, may_require in cases:
        assert new["properties"].keys() - old["properties"].keys() <= may_add
        assert set(new["required"]) - set(old["required"]) <= may_require
        assert set(old["required"]) <= set(new["required"])
        for name, field in old["properties"].items():
            for key in ("type", "enum", "const", "default"):
                assert new["properties"][name].get(key) == field.get(key), f"{name}.{key}"
