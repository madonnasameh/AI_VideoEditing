"""Full packet scan and the version 4 probe report (decision 0014)."""
import json
import sys
from pathlib import Path

import pytest

from backend.services.media import cache_key, probe
from backend.services.media.cache_service import CachedMediaService
from backend.services.media.config import IngestConfig
from backend.services.media.derive_models import MediaMetadata
from backend.services.media.errors import ToolTimeout
from backend.services.media.models import DurationSource, ProbeReport, VfrBasis
from backend.services.media.probe_parse import PacketTally, longest_dropout_ms, tally_packet_line
from backend.services.media.proc import run_tool_lines
from backend.services.media.service import MediaIngestService
from tests.media.conftest import needs_ffmpeg, run_ffmpeg, upload

FIXTURES = Path(__file__).with_name("fixtures")  # written by the version 3 code with FFmpeg 9.1
SCHEMAS = Path(__file__).resolve().parents[2] / "schemas" / "artifacts"
CONTAINERS = [(".mp4", "aac"), (".mkv", "aac")]


def make_clip(path, *, seconds=6, video_filter="null", audio_filter="anull", audio_delay=0.0, audio_seconds=None,
              gop=30, acodec="aac"):
    run_ffmpeg("-f", "lavfi", "-i", f"testsrc2=size=160x120:rate=30:duration={seconds}",
               "-itsoffset", str(audio_delay), "-f", "lavfi", "-i",
               f"sine=sample_rate=48000:duration={audio_seconds or seconds}",
               "-vf", video_filter, "-af", f"asetnsamples=48,{audio_filter}", "-fps_mode", "passthrough",
               "-c:v", "libx264", "-g", str(gop), "-sc_threshold", "0", "-pix_fmt", "yuv420p",
               "-c:a", acodec, str(path))
    return path


def probe_clip(env, clip):
    response = upload(env, clip)
    assert response.status_code == 201, response.text
    return env.store.read_metadata("p1", response.json()["video_id"])


def codes(report):
    return [warning.code for warning in report.warnings]


def seconds_per_tick(stream):
    numerator, denominator = stream.time_base.split("/")
    return int(numerator) / int(denominator)


# ---- what is measured ---------------------------------------------------------------------------------
@needs_ffmpeg
@pytest.mark.parametrize(("suffix", "acodec"), CONTAINERS)
def test_scan_covers_every_packet_and_keyframe(env, tmp_path, suffix, acodec):
    report = probe_clip(env, make_clip(tmp_path / f"a{suffix}", acodec=acodec))
    video, audio = report.video_streams[0], report.audio_streams[0]
    assert report.schema_version == 4
    assert (video.packet_scan.packets_read, video.packet_scan.discarded_packets) == (180, 0)
    assert video.packet_scan.first_pts == video.start_presentation
    assert video.packet_scan.end_time_ms == pytest.approx(6000, abs=30)
    assert video.packet_scan.keyframe_count == 6
    times = [pts * seconds_per_tick(video) for pts in video.packet_scan.keyframe_pts]
    assert times == pytest.approx([0, 1, 2, 3, 4, 5], abs=0.03)
    assert audio.packet_scan.packets_read > 250
    assert audio.packet_scan.end_time_ms == pytest.approx(6000, abs=60)
    assert "PACKET_SCAN_UNAVAILABLE" not in codes(report)


@needs_ffmpeg
def test_keyframe_positions_are_left_out_above_the_limit(env, tmp_path):
    service = MediaIngestService(IngestConfig(max_stored_keyframes=5), env.store)
    clip = make_clip(tmp_path / "a.mp4")

    async def chunks():
        yield clip.read_bytes()

    import asyncio
    _, report = asyncio.run(service.ingest("p1", clip.name, chunks()))
    scan = report.video_streams[0].packet_scan
    assert scan.keyframe_count == 6 and scan.keyframe_pts is None


@needs_ffmpeg
def test_variable_frame_rate_late_in_the_file_is_found(env, tmp_path):
    """Frames are dropped only after frame 400; the sample of 256 packets sees nothing wrong."""
    clip = make_clip(tmp_path / "late.mp4", seconds=30, video_filter="select='lt(n,400)+mod(n,60)'")
    video = probe_clip(env, clip).video_streams[0]
    assert video.packet_timing.irregular_intervals == 0
    assert video.packet_scan.is_vfr is True
    assert (video.is_vfr, video.vfr_basis) == (True, VfrBasis.PACKET_SCAN_IRREGULAR)


@needs_ffmpeg
def test_constant_frame_rate_is_confirmed(env, tmp_path):
    video = probe_clip(env, make_clip(tmp_path / "cfr.mp4")).video_streams[0]
    assert (video.is_vfr, video.vfr_basis) == (False, VfrBasis.PACKET_SCAN_REGULAR)


@needs_ffmpeg
def test_matroska_duration_is_a_duration_not_the_end_time(env, tmp_path):
    audio = {}
    for suffix in (".mp4", ".mkv"):
        clip = make_clip(tmp_path / f"late{suffix}", audio_delay=1.5, audio_seconds=4)
        audio[suffix] = probe_clip(env, clip).audio_streams[0]
    assert audio[".mkv"].duration_source is DurationSource.PACKET_SCAN
    assert audio[".mp4"].duration_source is DurationSource.STREAM
    for stream in audio.values():
        assert stream.duration_ms == pytest.approx(4000, abs=60)
        assert stream.packet_scan.end_time_ms == pytest.approx(5500, abs=60)


# ---- dropouts -----------------------------------------------------------------------------------------
@needs_ffmpeg
@pytest.mark.parametrize(("suffix", "acodec"), CONTAINERS)
@pytest.mark.parametrize(("dropout_ms", "warns"), [(2000, True), (300, False)])
def test_long_dropout_is_reported(env, tmp_path, suffix, acodec, dropout_ms, warns):
    gap = f"aselect='not(between(t,2,{2 + dropout_ms / 1000 - 0.0001}))'"
    report = probe_clip(env, make_clip(tmp_path / f"gap{suffix}", audio_filter=gap, acodec=acodec))
    audio = report.audio_streams[0]
    assert audio.packet_scan.max_gap_pts * seconds_per_tick(audio) * 1000 == pytest.approx(dropout_ms + 21, abs=15)
    assert ("AUDIO_DROPOUT" in codes(report)) is warns


def test_opus_pausing_in_silence_is_not_a_reported_dropout():
    """Opus may send one packet every 400 ms in silence."""
    tally = PacketTally()
    for pts in [*range(0, 200, 20), *range(600, 2000, 20)]:
        tally_packet_line(f"stream_index=1|pts={pts}|duration=20|flags=K_".encode(), {1: tally})
    assert 0 < longest_dropout_ms(tally, "1/1000") <= IngestConfig().audio_dropout_warn_ms


# ---- reading ffprobe ----------------------------------------------------------------------------------
def test_packet_lines_are_read_by_name():
    tally = PacketTally()
    for line in (
        b"stream_index=0|pts=0|duration=512|flags=K_|side_data|side_data_type=Skip Samples|flags=x\n",
        b"side_data_type=New Extradata|\n",
        b"\n",
        b"stream_index=7|pts=5|duration=1|flags=K_\n",  # not a wanted stream
        b"stream_index=0|pts=-1024|duration=1024|flags=KD\n",  # discarded by the container
        b"stream_index=0|pts=N/A|duration=512|flags=__\n",
        b"stream_index=0|pts=512|duration=N/A|flags=__\r\n",
        b"\xff\xfe garbage | = |\n",
    ):
        tally_packet_line(line, {0: tally})
    assert (tally.packets_read, tally.discarded) == (4, 1)
    assert list(tally.pts) == [0, 512] and list(tally.keyframes) == [0]
    assert (tally.known_end, tally.open_pts) == (512, 512)


def test_output_larger_than_the_capture_limit_is_read_completely():
    count = 0

    def on_line(line):
        nonlocal count
        count += 1

    code = "import sys\nfor _ in range(400_000): sys.stdout.write('x' * 59 + '\\n')"  # 24 MB
    result = run_tool_lines([sys.executable, "-c", code], timeout_s=60, on_line=on_line)
    assert result.returncode == 0 and count == 400_000


def test_line_reader_stops_a_tool_that_hangs():
    with pytest.raises(ToolTimeout):
        run_tool_lines([sys.executable, "-c", "import time; time.sleep(30)"], timeout_s=0.5, on_line=lambda line: None)


def test_line_reader_returns_exit_code_and_stderr():
    code = "import sys; print('a'); sys.stderr.write('bad'); sys.exit(3)"
    result = run_tool_lines([sys.executable, "-c", code], timeout_s=30, on_line=lambda line: None)
    assert (result.returncode, result.stderr) == (3, "bad")


@needs_ffmpeg
def test_failed_scan_is_reported_and_does_not_reject_the_lecture(env, sample_mp4, monkeypatch):
    monkeypatch.setattr(probe, "scan_packets", lambda *args: (None, "packet scan timed out"))
    report = probe_clip(env, sample_mp4)
    assert "PACKET_SCAN_UNAVAILABLE" in codes(report)
    assert report.video_streams[0].packet_scan is None
    assert report.video_streams[0].vfr_basis is VfrBasis.PACKET_SAMPLE_REGULAR


# ---- old files ----------------------------------------------------------------------------------------
def test_real_version_3_report_can_still_be_read(env):
    text = (FIXTURES / "probe_report_v3.json").read_text("utf-8")
    source_id = json.loads(text)["source_id"]
    folder = env.store.video_dir("p1", source_id)
    folder.mkdir(parents=True)
    (folder / "metadata.json").write_text(text, "utf-8")
    report = env.store.read_metadata("p1", source_id)
    assert report.schema_version == 3
    assert all(s.packet_scan is None for s in (*report.video_streams, *report.audio_streams))
    assert report.audio_streams[0].duration_ms == 5521  # the old value: really the end time


def test_real_version_1_media_metadata_can_still_be_read():
    metadata = MediaMetadata.model_validate_json((FIXTURES / "media_metadata_v1.json").read_text("utf-8"))
    assert (metadata.schema_version, metadata.source.schema_version) == (1, 3)


@pytest.mark.parametrize("version", [2, 5])
def test_other_versions_are_rejected(version):
    data = json.loads((FIXTURES / "probe_report_v3.json").read_text("utf-8")) | {"schema_version": version}
    with pytest.raises(ValueError):
        ProbeReport.model_validate(data)


@needs_ffmpeg
def test_old_reports_and_media_are_rebuilt_once(env, sample_mp4, monkeypatch):
    video_id = upload(env, sample_mp4).json()["video_id"]
    service = CachedMediaService(env.store, env.ingest_cfg)
    with monkeypatch.context() as old:
        old.setattr(cache_key, "PROBE_STAGE_VERSION", "1")
        service.derived("p1", video_id)
        assert service.derived("p1", video_id).hit is True
    rebuilt = service.derived("p1", video_id)
    assert rebuilt.hit is False
    assert (rebuilt.metadata.schema_version, rebuilt.metadata.source.schema_version) == (2, 4)
    assert rebuilt.source_map.schema_version == 1
    assert service.derived("p1", video_id).hit is True


def test_committed_schemas_were_regenerated():
    versions = {"probe_report": [3, 4], "media_metadata": [1, 2]}
    for name, expected in versions.items():
        schema = json.loads((SCHEMAS / f"{name}.schema.json").read_text("utf-8"))
        assert schema["properties"]["schema_version"]["enum"] == expected
        assert "VideoPacketScan" in schema["$defs"]
