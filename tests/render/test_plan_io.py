"""Building, loading and saving hand-written edit plans. No media files are needed."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from backend.services.media.models import ContainerClass, ProbeReport, VideoStreamInfo
from backend.services.render.errors import EditPlanInvalid
from backend.services.render.models import EditPlan
from backend.services.render.plan_io import (
    from_manual_clips,
    load_edit_plan,
    save_edit_plan,
    total_output_duration_ms,
)
from backend.services.render.validate import validate_edl

THREE_CLIPS = Path(__file__).parent / "fixtures" / "three_clips.json"
GATE_1_TIMES = [(0, 30_000), (45_000, 90_000), (120_000, 150_000)]


@pytest.fixture
def report() -> ProbeReport:
    video = VideoStreamInfo(
        index=0, codec="h264", width=640, height=360, time_base="1/90000", duration_ms=155_000
    )
    return ProbeReport(
        source_id="vid_" + "a" * 32,
        file_name="lecture.mp4",
        sha256="b" * 64,
        size_bytes=1,
        duration_ms=155_000,
        container="mov,mp4",
        container_class=ContainerClass.ISOBMFF,
        video_streams=[video],
        audio_streams=[],
        selected_video_index=0,
    )


def codes(caught: pytest.ExceptionInfo[EditPlanInvalid]) -> list[tuple[str, int | None]]:
    return [(issue.code, issue.clip_index) for issue in caught.value.issues]


# ---- from_manual_clips -------------------------------------------------------------------------


def test_manual_clips_make_a_valid_plan(report: ProbeReport):
    plan = from_manual_clips(GATE_1_TIMES, report, plan_id="gate1")
    assert validate_edl(plan, report) == []
    assert [clip.id for clip in plan.clips] == ["c1", "c2", "c3"]
    assert [(c.source.start_ms, c.source.end_ms) for c in plan.clips] == GATE_1_TIMES
    assert (plan.source_id, plan.source_sha256) == (report.source_id, report.sha256)
    assert total_output_duration_ms(plan) == plan.target_duration_ms == 105_000


def test_requested_length_is_kept_apart_from_the_planned_length(report: ProbeReport):
    plan = from_manual_clips(GATE_1_TIMES, report, plan_id="p", target_duration_ms=90_000)
    assert (plan.target_duration_ms, total_output_duration_ms(plan)) == (90_000, 105_000)


def test_touching_manual_clips_are_allowed(report: ProbeReport):
    plan = from_manual_clips([(0, 1_000), (1_000, 2_000)], report, plan_id="p")
    assert total_output_duration_ms(plan) == 2_000


@pytest.mark.parametrize(
    ("clips", "expected"),
    [
        ([], [("SCHEMA_INVALID", None)]),
        ([(2_000, 1_000)], [("CLIP_RANGE_EMPTY", 0)]),
        ([(0, 1_000), (5_000, 5_000)], [("CLIP_RANGE_EMPTY", 1)]),
        ([(0, 1_000.0)], [("SCHEMA_INVALID", 0)]),
        ([(5_000, 6_000), (0, 1_000)], [("CLIPS_NOT_CHRONOLOGICAL", 1)]),
    ],
)
def test_bad_manual_clips_blame_the_clip(
    report: ProbeReport, clips: list[tuple[int, int]], expected: list[tuple[str, int | None]]
):
    with pytest.raises(EditPlanInvalid) as caught:
        from_manual_clips(clips, report, plan_id="p")
    assert codes(caught) == expected


# ---- load and save -----------------------------------------------------------------------------


def test_save_and_load_keep_the_plan_and_its_arabic_text(tmp_path: Path):
    plan = load_edit_plan(THREE_CLIPS)
    path = tmp_path / "plan.json"
    save_edit_plan(plan, path)
    assert load_edit_plan(path) == plan
    assert "دالة الخسارة" in path.read_text("utf-8")


def test_file_with_a_byte_order_mark_loads(tmp_path: Path):
    path = tmp_path / "notepad.json"
    path.write_bytes(b"\xef\xbb\xbf" + THREE_CLIPS.read_bytes())
    assert load_edit_plan(path) == load_edit_plan(THREE_CLIPS)


@pytest.mark.parametrize("content", [b"", b"{", b'{"reason": "\xff"}'])
def test_file_that_is_not_json_is_rejected(tmp_path: Path, content: bytes):
    path = tmp_path / "broken.json"
    path.write_bytes(content)
    with pytest.raises(EditPlanInvalid, match="broken.json is not valid UTF-8 JSON") as caught:
        load_edit_plan(path)
    assert codes(caught) == [("JSON_INVALID", None)]


def test_missing_file_is_reported_as_missing(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        load_edit_plan(tmp_path / "none.json")


def test_loading_an_invalid_plan_is_rejected():
    with pytest.raises(EditPlanInvalid) as caught:
        load_edit_plan(THREE_CLIPS.with_name("invalid_overlap.json"))
    assert codes(caught) == [("CLIPS_OVERLAP", 1)]


def test_save_never_overwrites(tmp_path: Path):
    path = tmp_path / "plan.json"
    path.write_text("keep me", "utf-8")
    with pytest.raises(FileExistsError):
        save_edit_plan(load_edit_plan(THREE_CLIPS), path)
    assert path.read_text("utf-8") == "keep me"


def test_save_rejects_a_plan_changed_without_validation(tmp_path: Path):
    plan: EditPlan = load_edit_plan(THREE_CLIPS)
    broken = plan.model_copy(update={"clips": plan.clips[::-1]})
    with pytest.raises(EditPlanInvalid):
        save_edit_plan(broken, tmp_path / "plan.json")
    assert list(tmp_path.iterdir()) == []


def test_failed_save_leaves_no_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def fail(*_: object) -> None:
        raise OSError("disk error")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="disk error"):
        save_edit_plan(load_edit_plan(THREE_CLIPS), tmp_path / "plan.json")
    assert list(tmp_path.iterdir()) == []
