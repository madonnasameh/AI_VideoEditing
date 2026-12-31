"""Scenarios chosen to break the renderer. Real renders of synthetic video.

The first two use a source with very few frames per second, such as a recording of slides (decision 0027). The
three-hour source takes about a minute to build, so it only runs with ``-m slow``.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from backend.services.render.errors import EditPlanInvalid
from backend.services.render.render import render
from backend.services.render.stage import register_render_stage
from tests.fixtures.media import detect_beeps
from tests.render.test_render import (
    BEEP_TOLERANCE_MS,
    FAST,
    Source,
    cut,
    expected_numbers,
    ffmpeg,
    load_map,
    make_numbered,
    plan_for,
    report_for,
    shown_numbers,
)
from tests.render.test_stage import THREE_FILES, Project

pytest_plugins = ("tests.fixtures.media",)

LENGTH_TOLERANCE_MS = 50  # NFR-2
THREE_HOURS_S = 10_800
REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def sources(media_factory: object, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Folder for the sources. ``media_factory`` skips the tests without FFmpeg."""
    return tmp_path_factory.mktemp("qa_sources")


@pytest.fixture(scope="module")
def one_fps(sources: Path) -> Source:
    path = make_numbered(sources / "one_fps.mp4", rate="1")
    return path, report_for(path)


@pytest.fixture
def out(tmp_path: Path) -> Path:
    folder = tmp_path / "out"
    folder.mkdir()
    return folder / "cut.mp4"


def assert_pictures(source: Source, output: Path) -> None:
    """Every output frame shows the source frame that the time map names."""
    assert shown_numbers(output) == expected_numbers(source[0], load_map(output))


# ---- 1. few frames per second: the length ------------------------------------------------------
@pytest.mark.parametrize(
    "clips",
    [[(0, 1_400)], [(0, 1_000), (3_000, 3_500)]],
    ids=["speech-lost", "extra-material"],
)
def test_low_frame_rate_keeps_the_approved_length(
    one_fps: Source, out: Path, clips: list[tuple[int, int]]
):
    report = cut(one_fps, out, *clips)
    assert abs(report.duration_error_ms) <= LENGTH_TOLERANCE_MS
    assert_pictures(one_fps, out)


@pytest.mark.parametrize("rate", ["5", "10", "15"])
def test_repeated_frames_show_the_right_picture(sources: Path, out: Path, rate: str):
    path = make_numbered(sources / f"rate_{rate}.mp4", rate=rate)
    source = path, report_for(path)
    report = cut(source, out, (0, 1_400), (3_000, 4_140), (6_000, 7_333))
    assert abs(report.duration_error_ms) <= 25
    assert_pictures(source, out)


def test_length_that_cannot_be_kept_is_refused(one_fps: Source, out: Path):
    config = FAST.model_copy(update={"min_frame_rate": "1/1"})
    plan = plan_for(one_fps[1], (0, 1_400))
    with pytest.raises(EditPlanInvalid, match="LENGTH_NOT_KEPT"):
        render(
            plan, one_fps[0], out, config, probe_report=one_fps[1], output_root=out.parent
        )  # fmt: skip
    assert not out.exists()


# ---- 2. a clip that is shorter than half a frame -----------------------------------------------
def test_three_half_second_clips_at_one_fps(one_fps: Source, out: Path):
    # Each clip has the default minimum length of 500 ms, so it must render.
    report = cut(one_fps, out, (0, 500), (2_000, 2_500), (4_000, 4_500))
    assert report.duration_error_ms == 0
    assert_pictures(one_fps, out)


def test_clip_shorter_than_half_a_frame_at_30_fps(sources: Path, out: Path):
    path = make_numbered(sources / "thirty_fps.mp4")
    probe = report_for(path)
    limits = FAST.edit_plan.model_copy(update={"min_clip_ms": 1})
    config = FAST.model_copy(update={"edit_plan": limits})
    # Cuts are rounded from the start of the output, and only c3 reaches the next frame.
    plan = plan_for(probe, (0, 1_000), (2_000, 2_016), (3_000, 3_020), (4_000, 4_010))
    with pytest.raises(EditPlanInvalid) as caught:
        render(plan, path, out, config, probe_report=probe, output_root=out.parent)
    found = [(issue.code, issue.clip_id, issue.clip_index) for issue in caught.value.issues]
    assert found == [("CLIP_WITHOUT_FRAME", "c2", 1), ("CLIP_WITHOUT_FRAME", "c4", 3)]


# ---- 3. a three-hour source --------------------------------------------------------------------
@pytest.mark.slow
def test_last_seconds_of_a_three_hour_source(sources: Path, out: Path):
    path = sources / "three_hours.mp4"
    luma = "if(mod(floor(N/pow(2,floor(X/8))),2),235,16)"
    video = f"nullsrc=s=128x32:r=5:d={THREE_HOURS_S},geq=lum='{luma}':cb=128:cr=128"
    beep = f"aevalsrc='0.5*sin(2*PI*1000*t)*lt(mod(t,1),0.04)':s=48000:d={THREE_HOURS_S}"
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", video,
            "-f", "lavfi", "-i", beep, "-c:v", "libx264", "-preset", "ultrafast", "-crf", "10",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "48k", str(path),
        ],
        check=True,
        timeout=600,
    )  # fmt: skip
    end_ms = THREE_HOURS_S * 1_000
    cut((path, report_for(path)), out, (0, 2_000), (end_ms - 5_000, end_ms))
    kept = [*range(10), *range(53_975, 54_000)]
    assert shown_numbers(out) == [n for n in kept for _ in range(4)]  # 5 fps becomes 20 fps
    beeps = [n * 1_000 for n in range(7)]
    assert detect_beeps(out) == pytest.approx(beeps, abs=BEEP_TOLERANCE_MS)


# ---- 4. sound that starts long after the picture -----------------------------------------------
def test_audio_that_starts_five_seconds_late(sources: Path, out: Path):
    whole = make_numbered(sources / "whole.mp4")
    path = sources / "late_audio.mp4"
    ffmpeg("-i", str(whole), "-itsoffset", "5", "-i", str(whole),
           "-map", "0:v", "-map", "1:a", "-c", "copy", str(path))  # fmt: skip
    cut((path, report_for(path)), out, (0, 3_000), (5_000, 7_500))
    beeps = [3_000, 4_000, 5_000]  # the first clip is silent
    assert detect_beeps(out) == pytest.approx(beeps, abs=BEEP_TOLERANCE_MS)


# ---- 5. a process that dies while the files are being published --------------------------------
DIE_AFTER_THE_VIDEO = """
import os, sys
from pathlib import Path
from backend import cli
real = os.replace
def replace(source, target):
    real(source, target)
    if Path(target).name == "output.mp4":
        os._exit(9)  # no cleanup runs, as when the process is killed
os.replace = replace
sys.exit(cli.main(["run", sys.argv[1], "--stage", "render"]))
"""


def test_killed_between_the_video_and_its_report(conn: Any, data_dir: Path, cfr_basic: Any):
    register_render_stage()
    project = Project(conn, data_dir, cfr_basic.path)
    project.plan([(0, 1_000), (3_000, 4_000)])
    env = {**os.environ, "LECTURE_EDITOR_DATA_DIR": str(data_dir), "PYTHONPATH": str(REPO)}

    killed = subprocess.run(
        [sys.executable, "-c", DIE_AFTER_THE_VIDEO, project.id],
        env=env, cwd=REPO, timeout=120, check=False,
    )  # fmt: skip
    assert killed.returncode == 9
    assert "output.mp4" in project.files()
    assert "output.render_report.json" not in project.files()

    again = subprocess.run(
        [sys.executable, "-m", "backend.cli", "run", project.id, "--stage", "render"],
        env=env, cwd=REPO, timeout=120, capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert again.returncode == 0, again.stderr
    assert "render: completed" in again.stdout
    assert project.files() == THREE_FILES
