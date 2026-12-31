"""Real renders of small synthetic videos (decisions 0019 to 0021).

Every frame of the numbered source shows its own number as 16 black or white blocks, so a test can tell which
source frame each output frame shows. The sound beeps at every whole second.
"""

from __future__ import annotations

import json
import os
import subprocess
from bisect import bisect_right
from collections.abc import Callable, Sequence
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from backend.services.media.config import IngestConfig
from backend.services.media.models import ContainerClass, ProbeReport
from backend.services.media.probe import probe_file, read_packet_pts
from backend.services.media.proc import run_tool
from backend.services.media.verify import sha256_file
from backend.services.render import render as render_module
from backend.services.render.config import RenderConfig
from backend.services.render.errors import (
    EditPlanInvalid,
    OutputExists,
    RenderOutputInvalid,
    RenderTimeout,
    RenderToolFailed,
    SourceChangedError,
    TimeMapMismatch,
    UnsafeOutputPath,
)
from backend.services.render.ffmpeg import Deadline
from backend.services.render.models import EditPlan
from backend.services.render.render import render
from backend.services.render.report import FailedRenderReport, RenderReport
from backend.services.render.time_map import TimeMap
from tests.fixtures.media import detect_beeps

pytest_plugins = ("tests.fixtures.media",)

SOURCE_ID = "vid_" + "1" * 32
WIDTH, HEIGHT, BLOCK = 128, 32, 8
SECONDS = 12
BEEP_TOLERANCE_MS = 3  # AAC and 1 ms detection blocks
# 30 fps, then nothing from 4 s to 6 s, then 10 fps.
VARIABLE = "if(lt(n,120),1,if(lt(n,180),0,not(mod(n,3))))"

FAST = RenderConfig(preset="ultrafast")
Source = tuple[Path, ProbeReport]


# ---- helpers -----------------------------------------------------------------------------------
def ffmpeg(*args: str) -> bytes:
    result = run_tool(["ffmpeg", "-nostdin", "-v", "error", "-y", *args], timeout_s=60)
    assert result.returncode == 0, result.stderr
    return result.stdout


def make_numbered(
    path: Path,
    *,
    rate: str = "30",
    keep: str = "1",
    offset: str = "0",
    audio: str = "",
    muxer: Sequence[str] = (),
) -> Path:
    luma = f"if(mod(floor(N/pow(2,floor(X/{BLOCK}))),2),235,16)"
    video = f"nullsrc=s={WIDTH}x{HEIGHT}:r={rate}:d={SECONDS},geq=lum='{luma}':cb=128:cr=128"
    beep = audio or f"aevalsrc='0.5*sin(2*PI*1000*t)*lt(mod(t,1),0.04)':s=48000:d={SECONDS}"
    ffmpeg(
        "-itsoffset", offset, "-f", "lavfi", "-i", video, "-itsoffset", offset, "-f", "lavfi", "-i", beep,
        "-vf", f"select='{keep}'", "-fps_mode", "passthrough", "-c:v", "libx264", "-preset", "ultrafast",
        "-crf", "10", "-pix_fmt", "yuv420p", "-c:a", "aac", *muxer, f"file:{path}",
    )  # fmt: skip
    return path


def report_for(path: Path, *, audio: int | None = None) -> ProbeReport:
    """A probe report made from the real probe, but also for files that ingestion would refuse."""
    container = ContainerClass.MATROSKA if path.suffix == ".mkv" else ContainerClass.ISOBMFF
    facts = probe_file(path, container, IngestConfig()).facts
    default = facts.audios[0].index if facts.audios else None
    return ProbeReport(
        source_id=SOURCE_ID,
        file_name=path.name,
        sha256=sha256_file(path),
        size_bytes=path.stat().st_size,
        duration_ms=facts.duration_ms or 1,
        container=facts.format_name,
        container_class=container,
        video_streams=facts.videos,
        audio_streams=facts.audios,
        selected_video_index=facts.videos[0].index,
        selected_audio_index=default if audio is None else audio,
        warnings=facts.warnings,
    )


def plan_for(report: ProbeReport, *clips: tuple[int, int], fade_ms: int = 0) -> EditPlan:
    return EditPlan(
        plan_id="render_test",
        version=1,
        created_by="human",
        source_id=report.source_id,
        source_sha256=report.sha256,
        status="draft",
        target_duration_ms=1_000,
        clips=[
            {
                "id": f"c{number}",
                "operation": "keep",
                "source": {"start_ms": start, "end_ms": end},
                "fade_in_ms": fade_ms,
                "fade_out_ms": fade_ms,
            }
            for number, (start, end) in enumerate(clips, start=1)
        ],
    )


def cut(source: Source, output: Path, *clips: tuple[int, int], **options: Any) -> RenderReport:
    path, report = source
    plan = plan_for(report, *clips, **options)
    return render(plan, path, output, FAST, probe_report=report, output_root=output.parent)


def load_map(output: Path) -> TimeMap:
    text = output.with_name(f"{output.stem}.time_map.json").read_text("utf-8")
    return TimeMap.model_validate_json(text)


def shown_numbers(path: Path) -> list[int]:
    """Read the number in every frame."""
    raw = ffmpeg("-i", f"file:{path}", "-map", "0:v", "-fps_mode", "passthrough",
                 "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1")  # fmt: skip
    middle = WIDTH * (HEIGHT // 2) + BLOCK // 2
    frames = range(0, len(raw), WIDTH * HEIGHT)
    return [
        sum((raw[at + middle + bit * BLOCK] > 128) << bit for bit in range(16)) for at in frames
    ]


def expected_numbers(source: Path, mapping: TimeMap) -> list[int]:
    """The last source frame at or before each mapped time (decisions 0016, 0022), from real timestamps."""
    config = IngestConfig(packet_sample_size=5_000)
    report = report_for(source)
    video = report.video_streams[0]
    pts, _, problem = read_packet_pts(source, report.container_class, video.index, config)
    assert pts is not None, problem
    base = Fraction(video.time_base) * 1000
    times = [value * base for value in sorted(pts)]
    numbers = shown_numbers(source)
    rate = Fraction(mapping.frame_rate)
    expected = []
    for segment in mapping.segments:
        for frame in range(segment.output_end_frame - segment.output_start_frame):
            at = segment.source_start_ms + frame * 1000 / rate
            expected.append(numbers[max(0, bisect_right(times, at + FAST.frame_rounding_ms) - 1)])
    return expected


def assert_beeps_follow_map(output: Path, source_beeps: list[int]) -> None:
    mapping = load_map(output)
    expected = [ms for beep in source_beeps if (ms := mapping.source_to_output(beep)) is not None]
    assert expected
    assert detect_beeps(output) == pytest.approx(expected, abs=BEEP_TOLERANCE_MS)


def leftovers(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.iterdir())


def assert_only_failure(output: Path, code: str | None = None) -> FailedRenderReport:
    """The reason is the only file left."""
    name = f"{output.stem}.render_report.json"
    assert leftovers(output.parent) == [name]
    failed = FailedRenderReport.model_validate_json(output.with_name(name).read_bytes())
    assert code in (None, failed.error.code)
    return failed


@pytest.fixture(scope="module")
def media_dir(media_factory: object, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Folder for the sources of this module. ``media_factory`` skips the tests without FFmpeg."""
    return tmp_path_factory.mktemp("render_sources")


@pytest.fixture(scope="module")
def numbered(media_dir: Path) -> Source:
    path = make_numbered(media_dir / "numbered.mp4")
    return path, report_for(path)


@pytest.fixture
def out(tmp_path: Path) -> Path:
    folder = tmp_path / "out"
    folder.mkdir()
    return folder / "cut.mp4"


# ---- Gate 1 ------------------------------------------------------------------------------------
def test_three_clips_render_to_a_correct_video(numbered: Source, out: Path):
    path, probe = numbered
    before = (path.stat().st_mtime_ns, sha256_file(path))
    report = cut(numbered, out, (0, 2_500), (4_000, 6_510), (9_000, 11_000))

    mapping = load_map(out)
    assert shown_numbers(out) == expected_numbers(path, mapping)
    assert_beeps_follow_map(out, [n * 1_000 for n in range(SECONDS)])
    assert len(shown_numbers(out)) == 210  # 7010 ms
    assert report.duration_error_ms == report.duration_ms - 7_010
    assert abs(report.duration_error_ms) <= 50  # NFR-2
    assert abs(report.video_duration_ms - (report.audio_duration_ms or 0)) <= 40  # NFR-4
    assert (path.stat().st_mtime_ns, sha256_file(path)) == before
    assert probe.sha256 == report.source_sha256


def test_report_and_time_map_are_saved_and_agree(numbered: Source, out: Path):
    report = cut(numbered, out, (1_000, 3_000))
    assert leftovers(out.parent) == ["cut.mp4", "cut.render_report.json", "cut.time_map.json"]
    saved = json.loads((out.parent / "cut.render_report.json").read_text("utf-8"))
    assert RenderReport.model_validate(saved) == report
    load_map(out).require_output(report.output_sha256)
    assert report.output_sha256 == sha256_file(out)
    assert report.plan_id == "render_test"
    assert report.ffmpeg_version
    assert report.wall_time_ms > 0
    assert report.decode_ok
    assert "[v]" in report.filter_graph
    assert report.argv[0].endswith(("ffmpeg", "ffmpeg.exe", "ffmpeg.EXE"))
    assert report.warnings == []


def test_same_input_gives_the_same_file(numbered: Source, tmp_path: Path):
    first = cut(numbered, tmp_path / "a.mp4", (500, 2_000), (5_000, 6_000))
    second = cut(numbered, tmp_path / "b.mp4", (500, 2_000), (5_000, 6_000))
    assert first.output_sha256 == second.output_sha256


def test_many_clips_do_not_drift(numbered: Source, out: Path):
    clips = [(n * 600 + 7, n * 600 + 520) for n in range(19)]
    cut(numbered, out, *clips)
    assert shown_numbers(out) == expected_numbers(numbered[0], load_map(out))


def test_ntsc_rate_stays_exact(media_dir: Path, out: Path):
    path = make_numbered(media_dir / "ntsc.mp4", rate="30000/1001")
    clips = [(n * 1_100 + 13, n * 1_100 + 1_002) for n in range(10)]
    report = cut((path, report_for(path)), out, *clips)
    assert report.frame_rate == "30000/1001"
    assert load_map(out).render_check.max_frame_error_ms == 0
    assert shown_numbers(out) == expected_numbers(path, load_map(out))


@pytest.mark.parametrize("suffix", [".mp4", ".mkv"])
def test_last_frame_that_is_held_for_seconds(
    numbered: Source, tmp_path: Path, out: Path, suffix: str
):
    # A screen recorder writes nothing while a slide stands still, also at the end.
    path = tmp_path / f"held{suffix}"
    hold = "setts=duration=if(eq(N\\,179)\\,90*DURATION\\,DURATION)"
    ffmpeg("-i", f"file:{numbered[0]}", "-map", "0:v", "-frames:v", "180", "-c", "copy", "-bsf:v", hold,
           f"file:{path}")  # fmt: skip
    probe = report_for(path)
    scan = probe.video_streams[0].packet_scan
    assert scan is not None
    assert scan.end_time_ms == pytest.approx(8_967, abs=70)
    cut((path, probe), out, (5_000, 8_500))
    assert shown_numbers(out) == [*range(150, 180), *[179] * 75]


def test_cut_time_rounded_down_does_not_show_the_frame_before(media_dir: Path, out: Path):
    # Frame 100 of this source starts at 3336.67 ms, and a plan can only say 3336 or 3337.
    path = make_numbered(media_dir / "ntsc_cut.mp4", rate="30000/1001")
    cut((path, report_for(path)), out, (3_336, 4_337))
    assert shown_numbers(out) == list(range(100, 130))


def test_touching_clips_equal_one_clip(numbered: Source, tmp_path: Path):
    split = cut(numbered, tmp_path / "split.mp4", (1_000, 2_010), (2_010, 4_000))
    whole = cut(numbered, tmp_path / "whole.mp4", (1_000, 4_000))
    assert split.output_sha256 == whole.output_sha256


def test_clip_may_run_to_the_last_frame(numbered: Source, out: Path):
    cut(numbered, out, (11_000, 12_000))
    assert shown_numbers(out) == list(range(330, 360))


def test_fades_soften_the_cut_and_keep_the_length(numbered: Source, tmp_path: Path):
    def peaks(path: Path) -> list[int]:
        """Loudest sample of every 5 ms."""
        raw = ffmpeg("-i", f"file:{path}", "-map", "0:a", "-ac", "1", "-f", "s16le", "pipe:1")
        samples = np.abs(np.frombuffer(raw, dtype="<i2").astype(int))
        return [int(block.max()) for block in np.array_split(samples, samples.size // 240)]

    # Beeps start the clip and, from 1000 to 1020 ms, end it, so both fades have sound to work on.
    plain = cut(numbered, tmp_path / "plain.mp4", (2_000, 3_020))
    faded = cut(numbered, tmp_path / "faded.mp4", (2_000, 3_020), fade_ms=20)
    before, after = peaks(tmp_path / "plain.mp4"), peaks(tmp_path / "faded.mp4")
    assert after[0] < before[0] / 2  # 0 to 5 ms
    assert after[6] == pytest.approx(before[6], rel=0.05)  # 30 to 35 ms, after the fade
    assert after[203] < before[203] / 2  # 1015 to 1020 ms
    assert faded.duration_ms == plain.duration_ms


# ---- unusual sources ---------------------------------------------------------------------------
def test_variable_frame_rate(media_dir: Path, out: Path):
    path = make_numbered(media_dir / "variable.mp4", keep=VARIABLE)
    probe = report_for(path)
    assert probe.video_streams[0].is_vfr
    # The second clip starts where no frame starts for 2 s: it must show the frame before the gap.
    report = cut((path, probe), out, (1_000, 3_000), (4_700, 8_000), (9_050, 11_933))
    assert report.frame_rate == "30/1"
    numbers = shown_numbers(out)
    assert numbers == expected_numbers(path, load_map(out))
    assert numbers[60] == 119
    assert_beeps_follow_map(out, [n * 1_000 for n in range(SECONDS)])
    assert report.warnings[0].startswith("FRAME_RATE_CONVERTED")


@pytest.mark.parametrize("suffix", [".mp4", ".mkv"])
def test_source_that_starts_late(media_dir: Path, out: Path, suffix: str):
    path = make_numbered(media_dir / f"late{suffix}", offset="1.5")
    probe = report_for(path)
    assert probe.video_streams[0].start_time_ms == 1_500
    cut((path, probe), out, (1_500, 3_000), (6_000, 8_000))
    # Written out, not computed: Matroska rounds times to ms, which must not repeat or drop a frame.
    assert shown_numbers(out) == [*range(45), *range(135, 195)]
    assert_beeps_follow_map(out, [1_500 + n * 1_000 for n in range(SECONDS)])


def test_frames_hidden_before_the_start_stay_hidden(media_dir: Path, out: Path):
    # FFmpeg 9.1 stores frames before 0 as hidden, as in an MP4 that was trimmed without re-encoding.
    path = media_dir / "trimmed.mp4"
    make_numbered(path, offset="-0.5", muxer=("-avoid_negative_ts", "disabled", "-copyts"))
    probe = report_for(path)
    video = probe.video_streams[0]
    assert video.packet_scan is not None
    assert (video.start_time_ms, video.packet_scan.discarded_packets) == (0, 15)
    cut((path, probe), out, (0, 1_000), (6_000, 8_000))
    assert shown_numbers(out) == [*range(15, 45), *range(195, 255)]
    assert_beeps_follow_map(out, [500 + n * 1_000 for n in range(SECONDS - 1)])


def test_selected_audio_track(two_audio_streams: Any, out: Path):
    path = two_audio_streams.path
    probe = report_for(path, audio=2)
    cut((path, probe), out, (1_000, 3_000), (4_000, 5_500))
    assert_beeps_follow_map(out, list(two_audio_streams.spec.beeps_ms[1]))


def test_source_without_audio(no_audio: Any, out: Path):
    report = cut((no_audio.path, report_for(no_audio.path)), out, (1_000, 2_000), (4_000, 5_000))
    assert report.audio_duration_ms is None
    assert load_map(out).render_check.audio_end_ms is None
    assert report_for(out).audio_streams == []
    assert report.warnings[0].startswith("NO_AUDIO")


def test_rotated_source_becomes_upright(rotated_90: Any, out: Path):
    report = cut((rotated_90.path, report_for(rotated_90.path)), out, (1_000, 2_000))
    video = report_for(out).video_streams[0]
    assert (report.width, report.height) == (180, 320)
    assert (video.width, video.height, video.rotation) == (180, 320, 0)

    # Compared with FFmpeg's own upright version, because a turn in the wrong direction has the same size.
    def picture(path: Path, at: str) -> bytes:
        return ffmpeg("-ss", at, "-i", f"file:{path}", "-frames:v", "1", "-vf", "scale=18:32",
                      "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1")  # fmt: skip

    pairs = zip(picture(out, "0"), picture(rotated_90.path, "1"), strict=True)
    assert sum(abs(a - b) for a, b in pairs) / (18 * 32) < 6


def test_wide_pixels_and_odd_sizes(media_dir: Path, tmp_path: Path):
    source = "testsrc2=s={size}:r=30:d=2,setsar={sar}"
    for name, size, sar, pixels, expected in (
        ("wide", "240x180", "4/3", "yuv420p", (320, 180)),
        ("odd", "321x181", "1", "yuv444p", (320, 180)),
    ):
        path = media_dir / f"{name}.mp4"
        ffmpeg("-f", "lavfi", "-i", source.format(size=size, sar=sar), "-c:v", "libx264",
               "-preset", "ultrafast", "-pix_fmt", pixels, f"file:{path}")  # fmt: skip
        report = cut((path, report_for(path)), tmp_path / f"{name}.mp4", (500, 1_500))
        assert (report.width, report.height) == expected


@pytest.mark.parametrize(
    ("clips", "beeps"),
    [
        ([(1_000, 3_500), (8_000, 10_000)], [0, 1_000, 2_000]),  # the second clip is silent
        ([(6_000, 7_000), (8_000, 9_000)], []),  # no clip has sound
    ],
)
def test_audio_that_ends_early(
    media_dir: Path, out: Path, clips: list[tuple[int, int]], beeps: list[int]
):
    path = media_dir / "short_audio.mp4"
    if not path.exists():
        make_numbered(path, audio="aevalsrc='0.5*sin(2*PI*1000*t)*lt(mod(t,1),0.04)':s=48000:d=5")
    report = cut((path, report_for(path)), out, *clips)
    assert detect_beeps(out) == pytest.approx(beeps, abs=BEEP_TOLERANCE_MS)
    assert report.audio_duration_ms == pytest.approx(report.video_duration_ms, abs=40)


@pytest.mark.parametrize(
    "missing",
    ["between(t,3.2,3.9)", "between(mod(t,1),0.5,0.53)"],  # one long gap; 30 ms in every second
    ids=["long", "many-short"],
)
def test_audio_dropout_does_not_shift_later_sound(
    tmp_path: Path, out: Path, numbered: Source, missing: str
):
    path = tmp_path / "dropout.mkv"
    ffmpeg("-i", f"file:{numbered[0]}", "-af", f"asetnsamples=48,aselect='not({missing})'", "-c:v", "copy",
           "-c:a", "flac", f"file:{path}")  # fmt: skip
    cut((path, report_for(path)), out, (1_000, 7_500), (8_500, 11_500))
    assert_beeps_follow_map(out, [n * 1_000 for n in range(SECONDS)])
    # The gap must be real silence. Left as a jump in the timestamps, some players would close it.
    pcm = ffmpeg("-i", f"file:{out}", "-map", "0:a", "-ac", "1", "-f", "s16le", "pipe:1")
    assert len(pcm) / 2 / 48 == pytest.approx(9_500, abs=25)


def test_arabic_path_with_spaces_and_quotes(numbered: Source, tmp_path: Path):
    folder = tmp_path / "محاضرة it's 1, [a]; 100%"
    folder.mkdir()
    source = folder / "المصدر الأصلي.mp4"
    source.write_bytes(numbered[0].read_bytes())
    cut((source, numbered[1]), folder / "الناتج.mp4", (0, 1_000), (2_000, 3_000))
    assert len(shown_numbers(folder / "الناتج.mp4")) == 60


# ---- refusals and cleanup ----------------------------------------------------------------------
def test_existing_output_is_never_replaced(numbered: Source, out: Path):
    for name in ("cut.mp4", "cut.time_map.json", "cut.render_report.json"):
        existing = out.parent / name
        existing.write_text("mine")
        with pytest.raises(OutputExists, match=name):
            cut(numbered, out, (0, 1_000))
        assert existing.read_text() == "mine"
        existing.unlink()


def test_source_cannot_be_the_output(numbered: Source):
    before = sha256_file(numbered[0])
    with pytest.raises(UnsafeOutputPath):
        cut(numbered, numbered[0], (0, 1_000))
    assert sha256_file(numbered[0]) == before


def test_bad_output_paths(numbered: Source, tmp_path: Path):
    with pytest.raises(ValueError, match=r"\.mp4"):
        cut(numbered, tmp_path / "cut.mkv", (0, 1_000))
    with pytest.raises(FileNotFoundError):
        cut(numbered, tmp_path / "missing" / "cut.mp4", (0, 1_000))


def test_plan_past_the_end_is_refused(numbered: Source, out: Path):
    with pytest.raises(EditPlanInvalid, match="CLIP_PAST_SOURCE_END"):
        cut(numbered, out, (0, 60_000))
    assert_only_failure(out)


def test_changed_source_is_refused(numbered: Source, tmp_path: Path, out: Path):
    copy = tmp_path / "copy.mp4"
    data = bytearray(numbered[0].read_bytes())
    data[len(data) // 2] ^= 0xFF  # same size, other content
    copy.write_bytes(data)
    with pytest.raises(SourceChangedError):
        cut((copy, numbered[1]), out, (0, 1_000))
    with pytest.raises(SourceChangedError):
        cut((tmp_path / "gone.mp4", numbered[1]), out, (0, 1_000))
    assert_only_failure(out)


def test_source_that_changes_during_the_render_is_refused(
    numbered: Source, tmp_path: Path, out: Path, monkeypatch: pytest.MonkeyPatch
):
    copy = tmp_path / "copy.mp4"
    copy.write_bytes(numbered[0].read_bytes())
    real = render_module.verify_output

    def touch_then_verify(*args: Any, **kwargs: Any) -> Any:
        os.utime(copy, (1, 1))
        return real(*args, **kwargs)

    monkeypatch.setattr(render_module, "verify_output", touch_then_verify)
    with pytest.raises(SourceChangedError, match="during"):
        cut((copy, numbered[1]), out, (0, 1_000))
    assert_only_failure(out)


Breaker = Callable[[Path], None]


@pytest.mark.parametrize(
    ("damage", "error"),
    [
        (lambda path: path.write_bytes(b""), RenderOutputInvalid),
        (lambda path: path.write_bytes(path.read_bytes()[:-2_000]), TimeMapMismatch),
        (lambda path: overwrite_middle(path), RenderOutputInvalid),
        (lambda path: path.unlink(), RenderOutputInvalid),
        (lambda path: replace_with(path, "128x32", 29), TimeMapMismatch),
        (lambda path: replace_with(path, "64x64", 30), RenderOutputInvalid),
    ],
    ids=["empty", "truncated", "damaged-inside", "missing", "one-frame-short", "wrong-size"],
)
def test_wrong_file_is_rejected_although_ffmpeg_succeeded(
    numbered: Source, out: Path, monkeypatch: pytest.MonkeyPatch, damage: Breaker, error: type
):
    real = render_module.run_ffmpeg

    def run_then_damage(argv: list[str], **kwargs: Any) -> Any:
        done = real(argv, **kwargs)
        damage(Path(argv[-1].removeprefix("file:")))
        return done

    monkeypatch.setattr(render_module, "run_ffmpeg", run_then_damage)
    with pytest.raises(error):
        cut(numbered, out, (0, 1_000))
    assert_only_failure(out)


def overwrite_middle(path: Path) -> None:
    """Damage only the media data, so that the file still looks right to a probe."""
    data = bytearray(path.read_bytes())
    start = data.index(b"mdat") + (len(data) - data.index(b"mdat")) // 3
    data[start : start + 1_500] = b"\xff" * 1_500
    path.write_bytes(data)


def replace_with(path: Path, size: str, frames: int) -> None:
    ffmpeg("-f", "lavfi", "-i", f"testsrc2=s={size}:r=30", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
           "-frames:v", str(frames), "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
           "-movflags", "+faststart", f"file:{path}")  # fmt: skip


def test_damage_inside_the_source_is_not_hidden(numbered: Source, tmp_path: Path, out: Path):
    copy = tmp_path / "copy.mp4"
    copy.write_bytes(numbered[0].read_bytes())
    overwrite_middle(copy)
    probe = numbered[1].model_copy(update={"sha256": sha256_file(copy)})
    with pytest.raises(RenderToolFailed):
        cut((copy, probe), out, (0, 12_000))
    assert_only_failure(out)


def test_ffmpeg_failure_and_timeout_leave_nothing(numbered: Source, tmp_path: Path, out: Path):
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"not a video" * 1_000)
    probe = numbered[1].model_copy(
        update={"sha256": sha256_file(broken), "size_bytes": broken.stat().st_size}
    )
    with pytest.raises(RenderToolFailed) as caught:
        cut((broken, probe), out, (0, 1_000))
    assert caught.value.stderr_tail
    hurried = FAST.model_copy(update={"timeout_cap_s": 0.01})
    plan = plan_for(numbered[1], (0, 10_000))
    with pytest.raises(RenderTimeout):
        render(plan, numbered[0], out, hurried, probe_report=numbered[1], output_root=out.parent)
    assert_only_failure(out)


def test_failed_publish_leaves_nothing(
    numbered: Source, out: Path, monkeypatch: pytest.MonkeyPatch
):
    real = os.replace

    def refuse_report(source: Any, target: Any) -> None:
        if Path(target) == out.with_name("cut.render_report.json"):
            raise PermissionError("in use")
        real(source, target)

    monkeypatch.setattr(render_module.os, "replace", refuse_report)
    with pytest.raises(PermissionError):
        cut(numbered, out, (0, 1_000))
    assert leftovers(out.parent) == []


# ---- failure reports and interruptions ---------------------------------------------------------
def test_failure_is_saved_and_the_next_attempt_replaces_it(
    numbered: Source, out: Path, monkeypatch: pytest.MonkeyPatch
):
    with monkeypatch.context() as patch:
        patch.setattr(render_module, "run_ffmpeg", fail_like_ffmpeg)
        with pytest.raises(RenderToolFailed):
            cut(numbered, out, (0, 1_000))
    failed = assert_only_failure(out, "RENDER_TOOL_FAILED")
    assert failed.error.message == "FFmpeg failed (exit 187)"
    assert (failed.error.returncode, failed.error.stderr_tail) == (187, "no space left")
    assert failed.error.argv is not None
    assert failed.plan_id == "render_test"

    report = cut(numbered, out, (0, 1_000))
    assert report.output_file == "cut.mp4"
    saved = json.loads(out.with_name("cut.render_report.json").read_text("utf-8"))
    assert saved["status"] == "succeeded"


def fail_like_ffmpeg(argv: list[str], **_: Any) -> None:
    Path(argv[-1].removeprefix("file:")).write_bytes(b"half")
    raise RenderToolFailed(argv, 187, "no space left")


def test_every_problem_of_a_wrong_plan_is_in_the_report(numbered: Source, out: Path):
    with pytest.raises(EditPlanInvalid):
        cut(numbered, out, (0, 100), (5_000, 60_000))
    failed = assert_only_failure(out, "EDIT_PLAN_INVALID")
    codes = [problem.split(":")[0] for problem in failed.error.problems]
    assert codes == ["CLIP_TOO_SHORT", "CLIP_PAST_SOURCE_END"]


def test_unexpected_error_is_reported_too(
    numbered: Source, out: Path, monkeypatch: pytest.MonkeyPatch
):
    def full_disk(*_: Any, **__: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(render_module, "run_ffmpeg", full_disk)
    with pytest.raises(OSError, match="disk full"):
        cut(numbered, out, (0, 1_000))
    assert assert_only_failure(out, "INTERNAL_ERROR").error.message == "OSError: disk full"


def test_plan_for_another_file_is_a_changed_source(numbered: Source, out: Path):
    plan = plan_for(numbered[1], (0, 1_000)).model_copy(update={"source_sha256": "b" * 64})
    with pytest.raises(SourceChangedError):
        render(plan, numbered[0], out, FAST, probe_report=numbered[1], output_root=out.parent)
    assert_only_failure(out, "SOURCE_CHANGED")


def test_output_outside_the_root_writes_nothing(numbered: Source, out: Path, tmp_path: Path):
    plan = plan_for(numbered[1], (0, 1_000))
    outside = tmp_path / "elsewhere.mp4"
    with pytest.raises(UnsafeOutputPath):
        render(plan, numbered[0], outside, FAST, probe_report=numbered[1], output_root=out.parent)
    assert leftovers(tmp_path) == ["out"]
    assert leftovers(out.parent) == []


def test_ctrl_c_during_ffmpeg_leaves_nothing(
    numbered: Source, out: Path, monkeypatch: pytest.MonkeyPatch
):
    real = subprocess.Popen.wait
    interrupted: list[int] = []

    def wait(self: subprocess.Popen[bytes], timeout: float | None = None) -> int:
        if "-/filter_complex" in self.args and not interrupted:
            interrupted.append(self.pid)
            raise KeyboardInterrupt
        return real(self, timeout)

    monkeypatch.setattr(subprocess.Popen, "wait", wait)
    with pytest.raises(KeyboardInterrupt):
        cut(numbered, out, (0, 10_000))
    assert interrupted
    assert leftovers(out.parent) == []


@pytest.mark.parametrize("step", ["verify_output", "atomic_write_json"])
def test_ctrl_c_after_ffmpeg_leaves_nothing(
    numbered: Source, out: Path, monkeypatch: pytest.MonkeyPatch, step: str
):
    def interrupt(*_: Any, **__: Any) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(render_module, step, interrupt)
    with pytest.raises(KeyboardInterrupt):
        cut(numbered, out, (0, 1_000))
    assert leftovers(out.parent) == []


@pytest.mark.parametrize("last", ["cut.mp4", "cut.time_map.json", "cut.render_report.json"])
def test_ctrl_c_right_after_a_file_was_moved_leaves_nothing(
    numbered: Source, out: Path, monkeypatch: pytest.MonkeyPatch, last: str
):
    real = os.replace

    def move_then_interrupt(source: Any, target: Any) -> None:
        real(source, target)
        if Path(target) == out.with_name(last):
            raise KeyboardInterrupt

    monkeypatch.setattr(render_module.os, "replace", move_then_interrupt)
    with pytest.raises(KeyboardInterrupt):
        cut(numbered, out, (0, 1_000))
    assert leftovers(out.parent) == []


def test_file_that_appears_during_the_render_is_kept(
    numbered: Source, out: Path, monkeypatch: pytest.MonkeyPatch
):
    real = render_module.verify_output

    def someone_else_writes(*args: Any, **kwargs: Any) -> Any:
        out.with_name("cut.render_report.json").write_text('{"status": "succeeded"}')
        return real(*args, **kwargs)

    monkeypatch.setattr(render_module, "verify_output", someone_else_writes)
    with pytest.raises(OutputExists):
        cut(numbered, out, (0, 1_000))
    assert leftovers(out.parent) == ["cut.render_report.json"]
    assert "succeeded" in out.with_name("cut.render_report.json").read_text()


def test_late_result_is_not_published(numbered: Source, out: Path, monkeypatch: pytest.MonkeyPatch):
    real = render_module.verify_output
    deadline = Deadline(600)

    def slow(*args: Any, **kwargs: Any) -> Any:
        output = real(*args, **kwargs)
        monkeypatch.setattr(deadline, "_ends", 0.0)
        return output

    monkeypatch.setattr(render_module, "verify_output", slow)
    plan = plan_for(numbered[1], (0, 1_000))
    with pytest.raises(RenderTimeout, match="did not finish"):
        render(
            plan, numbered[0], out, FAST, probe_report=numbered[1], output_root=out.parent, deadline=deadline
        )  # fmt: skip
    assert_only_failure(out, "RENDER_TIMEOUT")


def test_length_is_the_plan_rounded_to_half_a_frame(media_dir: Path, out: Path):
    # 30 fps: 2 clips of 1015 ms are 60.9 frames, so 61 frames, 2033 ms.
    path = make_numbered(media_dir / "length.mp4")
    report = cut((path, report_for(path)), out, (0, 1_015), (3_000, 4_015))
    assert report.video_duration_ms == 2_033
    assert abs(report.duration_error_ms) <= 17 + FAST.time_map.av_tolerance_ms
