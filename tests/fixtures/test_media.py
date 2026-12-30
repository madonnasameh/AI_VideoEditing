"""The generated clips are what they claim to be, and ``detect_beeps`` finds beeps within 10 ms."""

from __future__ import annotations

import json
from collections import Counter
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from backend.services.media.config import IngestConfig
from backend.services.media.models import ContainerClass, VfrBasis
from backend.services.media.probe import ProbeFacts, probe_file
from backend.services.media.proc import resolve_tool, run_tool
from tests.fixtures.media import (
    CONFIG,
    BeepClipMaker,
    ClipSpec,
    MediaFactory,
    MediaFixtureError,
    MediaSample,
    detect_beeps,
)

pytest_plugins = ("tests.fixtures.media",)

TOLERANCE_MS = 10
ALL_CLIPS = [
    "cfr_basic", "cfr_basic_16k", "vfr", "no_audio", "two_audio_streams", "rotated_90", "nonzero_start_time",
]  # fmt: skip


def near(times_ms: list[int]) -> Any:
    return pytest.approx(times_ms, abs=TOLERANCE_MS)


def ffprobe(path: Path, *args: str) -> dict[str, Any]:
    argv = [resolve_tool("ffprobe"), "-v", "error", "-of", "json", *args, str(path)]
    result = run_tool(argv, timeout_s=CONFIG.timeout_s)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def phase2_facts(clip: MediaSample) -> ProbeFacts:
    return probe_file(clip.path, ContainerClass.ISOBMFF, IngestConfig()).facts


def frame_ticks(path: Path) -> list[int]:
    entries = ["-select_streams", "v:0", "-show_entries", "packet=pts"]
    return sorted(packet["pts"] for packet in ffprobe(path, *entries)["packets"])


# ---- the clips -----------------------------------------------------------------------------------------
@pytest.mark.parametrize("name", ALL_CLIPS)
def test_clip_is_small_quick_and_beeps_where_it_says(
    name: str, request: pytest.FixtureRequest
) -> None:
    clip: MediaSample = request.getfixturevalue(name)
    assert clip.path.stat().st_size < CONFIG.max_bytes
    assert clip.build_s < CONFIG.max_build_s
    for track, beeps_ms in enumerate(clip.spec.beeps_ms):
        assert detect_beeps(clip.path, audio_index=track) == near(list(beeps_ms))


@pytest.mark.parametrize(("name", "rate"), [("cfr_basic", 48_000), ("cfr_basic_16k", 16_000)])
def test_cfr_basic(name: str, rate: int, request: pytest.FixtureRequest) -> None:
    clip: MediaSample = request.getfixturevalue(name)
    facts = phase2_facts(clip)
    video, audio = facts.videos[0], facts.audios[0]
    assert (video.width, video.height, video.avg_frame_rate) == (640, 360, "30/1")
    assert (video.is_vfr, video.vfr_basis) == (False, VfrBasis.PACKET_SCAN_REGULAR)
    assert (video.start_time_ms, video.duration_ms) == (0, 20_000)
    assert (audio.sample_rate, audio.channels) == (rate, 1)
    assert len(frame_ticks(clip.path)) == 600
    assert clip.beeps_ms == list(range(0, 20_000, 1_000))


def test_vfr_has_really_uneven_frames(vfr: MediaSample) -> None:
    video = phase2_facts(vfr).videos[0]
    assert (video.is_vfr, video.vfr_basis) == (True, VfrBasis.PACKET_SCAN_IRREGULAR)
    assert video.real_frame_rate != video.avg_frame_rate
    ticks = frame_ticks(vfr.path)
    second = int(video.time_base.split("/")[1])
    steps = Counter(round((after - before) * 60 / second) for before, after in pairwise(ticks))
    # Frames kept per section, in 1/60 s steps: 60 at 30 fps, 30 at 10 fps, 60 at 60 fps, 30 at 15 fps.
    assert steps == {2: 60, 6: 30, 1: 60, 4: 29}


def test_no_audio(no_audio: MediaSample) -> None:
    streams = ffprobe(no_audio.path, "-show_streams")["streams"]
    assert [stream["codec_type"] for stream in streams] == ["video"]
    assert no_audio.beeps_ms == []


def test_two_audio_streams_can_be_told_apart(two_audio_streams: MediaSample) -> None:
    streams = ffprobe(two_audio_streams.path, "-show_streams")["streams"]
    assert [stream["codec_type"] for stream in streams] == ["video", "audio", "audio"]
    assert detect_beeps(two_audio_streams.path, audio_index=1)[0] == near(500)


def test_rotated_90_is_metadata_only(rotated_90: MediaSample) -> None:
    video = phase2_facts(rotated_90).videos[0]
    assert (video.width, video.height, video.rotation) == (320, 180, 90)


def test_nonzero_start_time(nonzero_start_time: MediaSample) -> None:
    facts = phase2_facts(nonzero_start_time)
    assert facts.videos[0].start_time_ms == 1_500
    # AAC encoder priming puts the first audio packet one 21 ms frame early.
    assert facts.audios[0].start_time_ms == pytest.approx(1_500, abs=25)
    assert nonzero_start_time.beeps_ms[0] == 2_000


# ---- beeps_known and the cache -------------------------------------------------------------------------
@pytest.mark.parametrize(
    "beeps_ms", [[0, 100, 200], [1, 333, 1_237, 2_999, 7_501], [4_960], list(range(50, 9_000, 150))]
)
def test_beeps_known(beeps_known: BeepClipMaker, beeps_ms: list[int]) -> None:
    clip = beeps_known(beeps_ms)
    assert clip.beeps_ms == beeps_ms
    assert clip.build_s < CONFIG.max_build_s
    assert detect_beeps(clip.path) == near(beeps_ms)


def test_equal_requests_share_one_file(beeps_known: BeepClipMaker) -> None:
    assert beeps_known([700]) is beeps_known((700,), duration_ms=2_000)
    assert beeps_known([700]).path != beeps_known([800]).path


@pytest.mark.parametrize(
    ("beeps_ms", "duration_ms"),
    [([-1], 2_000), ([1_990], 2_000), ([500, 550], 2_000), ([900, 300], 2_000), ([0], 60_001)],
)
def test_impossible_beeps_are_refused(
    beeps_known: BeepClipMaker, beeps_ms: list[int], duration_ms: int
) -> None:
    with pytest.raises(ValueError, match="must"):
        beeps_known(beeps_ms, duration_ms)


def test_failed_build_reports_the_call_and_leaves_nothing(tmp_path: Path) -> None:
    factory = MediaFactory(tmp_path, resolve_tool("ffmpeg"))
    with pytest.raises(MediaFixtureError) as caught:
        factory.get(ClipSpec("broken", 1_000, (), size="not-a-size"))
    assert caught.value.returncode != 0
    assert "not-a-size" in " ".join(caught.value.argv)
    assert caught.value.stderr_tail
    assert list(tmp_path.iterdir()) == []


# ---- detect_beeps --------------------------------------------------------------------------------------
def test_beeps_move_with_a_cut(beeps_known: BeepClipMaker, tmp_path: Path) -> None:
    """What the renderer tests need: keep [1000, 3000) and [5000, 7000), then find the source moments."""
    clip = beeps_known([500, 1_400, 4_000, 5_250, 6_900], duration_ms=8_000)
    cut = "aselect='between(t,1,2.9999)+between(t,5,6.9999)',asetpts=N/SR/TB"
    output = tmp_path / "cut.mp4"
    argv = [resolve_tool("ffmpeg"), "-nostdin", "-v", "error", "-i", str(clip.path), "-vn"]
    argv += ["-af", f"asetnsamples=48,{cut}", "-c:a", "aac", str(output)]
    result = run_tool(argv, timeout_s=CONFIG.timeout_s)
    assert result.returncode == 0, result.stderr
    assert detect_beeps(output) == near([400, 2_250, 3_900])


def test_silent_track_has_no_beeps(beeps_known: BeepClipMaker) -> None:
    assert detect_beeps(beeps_known([], duration_ms=2_000).path) == []


def test_missing_track_is_an_error(no_audio: MediaSample) -> None:
    with pytest.raises(MediaFixtureError):
        detect_beeps(no_audio.path)
