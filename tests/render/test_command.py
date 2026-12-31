"""The FFmpeg command, checked as text, and how it is started. No test here runs FFmpeg."""

from __future__ import annotations

import hashlib
import subprocess
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from backend.services.media.models import (
    AudioStreamInfo,
    ContainerClass,
    PacketTimingSample,
    ProbeReport,
    VideoStreamInfo,
)
from backend.services.render import render as render_module
from backend.services.render.command import (
    RenderSpec,
    build_filter_graph,
    build_render_argv,
    build_render_spec,
    choose_frame_rate,
)
from backend.services.render.config import RenderConfig
from backend.services.render.errors import RenderError, RenderToolFailed
from backend.services.render.ffmpeg import run_ffmpeg
from backend.services.render.models import EditPlan
from backend.services.render.timing import frame_to_sample, ms_to_ffmpeg_s, ms_to_sample

# Characters that a shell would act on. All are allowed in Windows file names too.
SHELL_NAMES = [
    "a; touch pwned &.mp4",
    "$(touch pwned) `id`.mp4",
    "%PATH% ^& $HOME !x!.mp4",
    "it's a 'lecture' {1,2} [v].mp4",
    "-y.mp4",
    "محاضرة 1 && echo.mp4",
]
SOURCE_ID, SHA = "vid_" + "0" * 32, "a" * 64
CFG = RenderConfig()


def make_video(**changes: Any) -> VideoStreamInfo:
    values: dict[str, Any] = {
        "index": 0,
        "codec": "h264",
        "width": 1920,
        "height": 1080,
        "real_frame_rate": "30/1",
        "avg_frame_rate": "30/1",
        "is_vfr": False,
        "time_base": "1/90000",
    }
    return VideoStreamInfo(**(values | changes))


def make_audio(index: int = 1, **changes: Any) -> AudioStreamInfo:
    values: dict[str, Any] = {"index": index, "codec": "aac", "sample_rate": 44_100, "channels": 6}
    return AudioStreamInfo(**(values | changes))


def make_report(
    video: VideoStreamInfo | None = None,
    audios: tuple[AudioStreamInfo, ...] = (),
    selected: int = 1,
) -> ProbeReport:
    return ProbeReport(
        source_id=SOURCE_ID,
        file_name="lecture.mp4",
        sha256=SHA,
        size_bytes=1,
        duration_ms=600_000,
        container="mov,mp4",
        container_class=ContainerClass.ISOBMFF,
        video_streams=[video or make_video()],
        audio_streams=list(audios),
        selected_video_index=0,
        selected_audio_index=selected if audios else None,
    )


def make_plan(*clips: tuple[int, int] | tuple[int, int, int, int]) -> EditPlan:
    items = []
    for number, (start, end, *fades) in enumerate(clips, start=1):
        fade_in, fade_out = fades or (0, 0)
        items.append(
            {
                "id": f"c{number}",
                "operation": "keep",
                "source": {"start_ms": start, "end_ms": end},
                "fade_in_ms": fade_in,
                "fade_out_ms": fade_out,
            }
        )
    return EditPlan(
        plan_id="test_plan",
        version=1,
        created_by="human",
        source_id=SOURCE_ID,
        source_sha256=SHA,
        status="draft",
        target_duration_ms=1_000,
        clips=items,
    )


def spec_for(plan: EditPlan, report: ProbeReport | None = None) -> RenderSpec:
    return build_render_spec(plan, report or make_report(audios=(make_audio(),)), CFG)


def argv_for(spec: RenderSpec, cfg: RenderConfig = CFG) -> list[str]:
    return build_render_argv(
        "ffmpeg", Path("in.mp4"), Path("graph.txt"), Path("out.mp4"), spec, cfg
    )


def after(argv: list[str], option: str) -> str:
    return argv[argv.index(option) + 1]


def steps(ticks: int) -> PacketTimingSample:
    return PacketTimingSample(packets_read=100, intervals=99, median_interval_pts=ticks)


# ---- times -------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("ms", "text"), [(0, "0.000"), (7, "0.007"), (3_600_050, "3600.050"), (-40, "-0.040")]
)
def test_ms_are_written_without_floats(ms: int, text: str):
    assert ms_to_ffmpeg_s(ms) == text


def test_ms_to_sample_rounds_half_up():
    assert ms_to_sample(1, 48_000) == 48
    assert ms_to_sample(5, 44_100) == 221  # 220.5
    assert ms_to_sample(-40, 48_000) == -1_920


# ---- frame rate (decision 0020) ----------------------------------------------------------------
@pytest.mark.parametrize(
    ("stream", "expected"),
    [
        ({}, "30/1"),
        ({"real_frame_rate": "30000/1001", "avg_frame_rate": "30000/1001"}, "30000/1001"),
        ({"real_frame_rate": "24000/1001"}, "24000/1001"),
        ({"real_frame_rate": "20/1"}, "20/1"),
        ({"real_frame_rate": "15/1"}, "30/1"),  # low rates are multiplied (decision 0027)
        ({"real_frame_rate": "10/1", "avg_frame_rate": "10/1"}, "20/1"),
        ({"real_frame_rate": "15000/1001"}, "30000/1001"),
        ({"real_frame_rate": "1/1"}, "20/1"),
        ({"real_frame_rate": "120/1", "avg_frame_rate": "120/1"}, "60/1"),
        ({"real_frame_rate": "100/1", "avg_frame_rate": "100/1"}, "50/1"),
        ({"real_frame_rate": "120000/1001", "avg_frame_rate": None}, "60000/1001"),
        ({"real_frame_rate": "50/1", "packet_timing": steps(3_600)}, "25/1"),  # interlaced
        ({"avg_frame_rate": "20/1", "packet_timing": steps(3_000)}, "30/1"),  # last slide held
        ({"avg_frame_rate": "15/1"}, "30/1"),
        ({"is_vfr": True, "real_frame_rate": "60/1"}, "30/1"),
        ({"is_vfr": None}, "30/1"),
        ({"real_frame_rate": None, "avg_frame_rate": None}, "30/1"),
    ],
)
def test_frame_rate(stream: dict[str, Any], expected: str):
    assert choose_frame_rate(make_video(**stream), CFG) == expected


def test_frame_rate_limits_must_leave_room():
    assert RenderConfig(min_frame_rate="30/1", max_frame_rate="60/1")
    with pytest.raises(ValueError, match="at most half"):
        RenderConfig(min_frame_rate="31/1", max_frame_rate="60/1")


# ---- output size -------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("stream", "expected"),
    [
        ({}, (1920, 1080, False)),
        ({"rotation": 90}, (1080, 1920, False)),
        ({"rotation": 180}, (1920, 1080, False)),
        ({"width": 1365, "height": 767}, (1364, 766, True)),
        ({"width": 1440, "sample_aspect_ratio": "4:3"}, (1920, 1080, True)),
        ({"width": 1440, "sample_aspect_ratio": "4:3", "rotation": 270}, (1080, 1920, True)),
        ({"sample_aspect_ratio": "1:1"}, (1920, 1080, False)),
    ],
)
def test_output_is_upright_with_square_pixels_and_even(stream: dict[str, Any], expected: tuple):
    spec = spec_for(make_plan((0, 1_000)), make_report(make_video(**stream)))
    assert (spec.width, spec.height, spec.resize) == expected


# ---- pieces ------------------------------------------------------------------------------------
def test_pieces_follow_the_time_map():
    video = make_video(real_frame_rate="30000/1001", avg_frame_rate="30000/1001")
    plan = make_plan(*((n * 2_000, n * 2_000 + 1_001) for n in range(50)))
    spec = spec_for(plan, make_report(video, (make_audio(),)))
    last = spec.mapping.segments[-1].output_end_frame
    assert sum(piece.frames for piece in spec.pieces) == last
    expected = frame_to_sample(last, Fraction(30_000, 1_001), 48_000)
    assert sum(piece.samples for piece in spec.pieces) == expected


def test_touching_clips_are_one_piece_with_the_outer_fades():
    spec = spec_for(make_plan((0, 1_000, 10, 0), (1_000, 2_000, 0, 20), (5_000, 6_000)))
    first = spec.pieces[0]
    assert len(spec.pieces) == 2
    assert (first.start_ms, first.end_ms, first.frames) == (0, 2_000, 60)
    assert (first.fade_in_samples, first.fade_out_samples) == (480, 960)
    graph = build_filter_graph(spec, CFG)
    assert "afade=t=in:start_sample=0:nb_samples=480" in graph
    assert "afade=t=out:start_sample=95040:nb_samples=960" in graph
    assert graph.count("afade") == 2


def test_audio_is_filled_from_whichever_starts_first():
    plan = make_plan((2_000, 3_000))
    late = make_report(audios=(make_audio(start_time_ms=2_500),))
    early = make_report(audios=(make_audio(start_time_ms=700),))
    assert spec_for(plan, late).audio_first_sample == 96_000
    assert spec_for(plan, early).audio_first_sample == 33_600


def test_source_that_starts_before_zero():
    report = make_report(audios=(make_audio(start_time_ms=-60),))
    spec = spec_for(make_plan((-40, 960)), report)
    assert spec.audio_first_sample == -2_880
    graph = build_filter_graph(spec, CFG)
    assert "setpts=PTS-(-0.039)/TB" in graph
    assert "atrim=start=-0.040:end=0.960" in graph


# ---- the command -------------------------------------------------------------------------------
def test_graph_of_two_clips():
    graph = build_filter_graph(spec_for(make_plan((500, 1_500), (3_000, 5_000))), CFG)
    assert graph.splitlines() == [
        "[0:0]split=2[v0][v1];",
        (
            "[v0]settb=1/1000000,setpts=PTS-(0.501)/TB,fps=30/1:start_time=0:round=up,"
            "tpad=stop=-1:stop_mode=clone,trim=end_frame=30[vx0];"
        ),
        (
            "[v1]settb=1/1000000,setpts=PTS-(3.001)/TB,fps=30/1:start_time=0:round=up,"
            "tpad=stop=-1:stop_mode=clone,trim=end_frame=60[vx1];"
        ),
        "[vx0][vx1]concat=n=2:v=1:a=0,setsar=1,format=yuv420p,settb=1/30,setpts=N[v];",
        (
            "[0:1]aresample=async=1:min_hard_comp=0.01:first_pts=0:osr=48000,"
            "apad=whole_len=288000,asplit=2[a0][a1];"
        ),
        (
            "[a0]atrim=start=0.500:end=1.500,asetpts=PTS-(0.500)/TB,"
            "apad=whole_len=48000,atrim=end_sample=48000[ax0];"
        ),
        (
            "[a1]atrim=start=3.000:end=5.000,asetpts=PTS-(3.000)/TB,"
            "apad=whole_len=96000,atrim=end_sample=96000[ax1];"
        ),
        "[ax0][ax1]concat=n=2:v=0:a=1[a]",
    ]


@pytest.mark.parametrize("has_audio", [True, False])
def test_whole_argv(has_audio: bool):
    report = make_report(audios=(make_audio(),) if has_audio else ())
    argv = argv_for(spec_for(make_plan((0, 1_000)), report))
    audio = [
        "-map", "[a]", "-c:a", "aac", "-b:a", "160000", "-ac", "2", "-ar", "48000",
    ]  # fmt: skip
    assert argv == [
        "ffmpeg", "-nostdin", "-nostats", "-hide_banner", "-v", "error", "-xerror", "-n",
        "-copyts", "-protocol_whitelist", "file", "-f", "mov",
        "-i", f"file:{Path('in.mp4').resolve()}",
        "-/filter_complex", "graph.txt",
        "-map", "[v]", "-map_metadata", "-1", "-map_chapters", "-1",
        "-fps_mode", "passthrough",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        *(audio if has_audio else []),
        "-movflags", "+faststart",
        "-f", "mp4", f"file:{Path('out.mp4').resolve()}",
    ]  # fmt: skip


@pytest.mark.parametrize("name", SHELL_NAMES)
def test_odd_file_name_stays_one_argument(name: str):
    spec = spec_for(make_plan((0, 1_000)))
    source, output = Path("in") / name, Path("out") / name
    argv = build_render_argv("ffmpeg", source, Path("graph.txt"), output, spec, CFG)
    assert type(argv) is list
    assert all(type(argument) is str for argument in argv)
    plain = argv_for(spec)
    # Unchanged text: nothing is quoted or escaped, because no shell will read it.
    plain[plain.index("-i") + 1] = f"file:{source.resolve()}"
    plain[-1] = f"file:{output.resolve()}"
    assert argv == plain


def test_notes_in_the_plan_never_reach_the_command():
    plain = make_plan((0, 1_000), (2_000, 3_000))
    note = "'; $(touch pwned) [v];"
    clips = [c.model_copy(update={"reason": note, "teaching_unit_id": note}) for c in plain.clips]
    noted = plain.model_copy(update={"clips": clips})
    assert build_filter_graph(spec_for(noted), CFG) == build_filter_graph(spec_for(plain), CFG)
    assert argv_for(spec_for(noted)) == argv_for(spec_for(plain))


def test_ffmpeg_is_started_without_a_shell(monkeypatch: pytest.MonkeyPatch):
    calls: list[tuple[Any, dict[str, Any]]] = []

    def fake_popen(argv: Any, **options: Any) -> SimpleNamespace:
        calls.append((argv, options))
        return SimpleNamespace(wait=lambda timeout: 0)

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    argv = ["ffmpeg", *SHELL_NAMES]
    run_ffmpeg(argv, timeout_s=1, stderr_tail_lines=1)
    ((started, options),) = calls
    assert type(started) is list
    assert started == argv
    assert not options.get("shell")


@pytest.mark.parametrize("name", ["cut.mp4", "CUT.MP4", *SHELL_NAMES])
def test_ffmpeg_only_ever_writes_to_a_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
):
    source = tmp_path / "in.mp4"
    source.write_bytes(b"original")
    digest = hashlib.sha256(b"original").hexdigest()
    video = make_video(duration_ms=600_000)
    report = make_report(video).model_copy(update={"sha256": digest, "size_bytes": 8})
    plan = make_plan((0, 1_000)).model_copy(update={"source_sha256": digest})
    final = tmp_path / "out" / name
    final.parent.mkdir()
    written: list[Path] = []

    def write_then_fail(argv: list[str], **_: Any) -> None:
        target = Path(argv[-1].removeprefix("file:"))
        assert not target.exists()
        target.write_bytes(b"half a video")
        assert not final.exists()
        assert after(argv, "-i") == f"file:{source.resolve()}"
        written.append(target)
        raise RenderToolFailed(argv, 1, "")

    monkeypatch.setattr(render_module, "resolve_tool", lambda tool: tool)
    monkeypatch.setattr(render_module, "run_ffmpeg", write_then_fail)
    for _ in range(2):
        with pytest.raises(RenderToolFailed):
            render_module.render(
                plan, source, final, CFG, probe_report=report, output_root=final.parent
            )
        # The half-written file is gone too. Only the reason is left, and it does not block a new attempt.
        assert [path.name for path in final.parent.iterdir()] == [
            f"{final.stem}.render_report.json"
        ]

    first, second = written
    assert first.parent != second.parent  # two renders never share a file
    for target in written:
        assert target.name == "output.mp4"
        assert target.parent.name.startswith(".render-")
        assert target.parent.parent == final.parent.resolve()  # same disk, for an atomic move
    assert source.read_bytes() == b"original"


def test_argv_uses_the_configuration():
    cfg = RenderConfig(crf=18, preset="medium", audio_bitrate_bps=96_000)
    argv = argv_for(spec_for(make_plan((0, 1_000))), cfg)
    assert [after(argv, o) for o in ("-c:v", "-crf", "-preset", "-pix_fmt")] == [
        "libx264",
        "18",
        "medium",
        "yuv420p",
    ]
    assert [after(argv, o) for o in ("-c:a", "-b:a", "-ar", "-ac")] == [
        "aac",
        "96000",
        "48000",
        "2",
    ]
    assert after(argv, "-movflags") == "+faststart"
    assert "-n" in argv
    assert "-y" not in argv
    assert argv.index("-f") < argv.index("-i")  # the forced demuxer is an input option


def test_index_is_moved_to_the_front_only_if_asked():
    argv = argv_for(spec_for(make_plan((0, 1_000))), RenderConfig(faststart=False))
    assert "-movflags" not in argv


def test_odd_size_is_scaled_after_the_join():
    spec = spec_for(make_plan((0, 1_000)), make_report(make_video(width=1365, height=767)))
    assert "concat=n=1:v=1:a=0,scale=1364:766:flags=bicubic,setsar=1" in build_filter_graph(
        spec, CFG
    )


def test_report_without_its_selected_video_is_refused():
    report = make_report().model_copy(update={"selected_video_index": 7})
    with pytest.raises(RenderError, match="no selected video stream"):
        spec_for(make_plan((0, 1_000)), report)


def test_selected_audio_stream_is_used_not_the_first():
    report = make_report(audios=(make_audio(1), make_audio(2, channels=1)), selected=2)
    spec = spec_for(make_plan((0, 1_000)), report)
    assert "[0:2]aresample" in build_filter_graph(spec, CFG)
    assert after(argv_for(spec), "-ac") == "1"


def test_source_without_audio_gets_no_audio_options():
    spec = spec_for(make_plan((0, 1_000, 10, 10)), make_report())
    argv = argv_for(spec)
    assert "[a]" not in argv
    assert "-c:a" not in argv
    assert "0:1" not in build_filter_graph(spec, CFG)


def test_command_line_does_not_grow_with_the_plan():
    short = argv_for(spec_for(make_plan((0, 1_000))))
    long = argv_for(spec_for(make_plan(*((n * 1_000, n * 1_000 + 500) for n in range(500)))))
    assert long == short


def test_same_input_gives_the_same_command():
    plan = make_plan((0, 1_000), (4_000, 5_500))
    assert spec_for(plan) == spec_for(plan)
    assert build_filter_graph(spec_for(plan), CFG) == build_filter_graph(spec_for(plan), CFG)
