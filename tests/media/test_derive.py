import array
import hashlib
import os
import re
import stat
import struct
import subprocess
import wave

import pytest

from backend.services.media import cache_key, derive, derive_plan, verify
from backend.services.media.cache_service import CachedMediaService
from backend.services.media.config import DeriveConfig
from backend.services.media.derive import generate_derived_media
from backend.services.media.errors import OutputInvalid
from tests.media.conftest import make_video, needs_ffmpeg, run_ffmpeg, upload

pytestmark = needs_ffmpeg


def _derive(env, path, name=None):
    video_id = upload(env, path, name).json()["video_id"]
    return video_id, generate_derived_media(env.store, "p1", video_id, ingest_cfg=env.ingest_cfg, derive_cfg=env.derive_cfg)


def test_four_artifacts_and_original_untouched(env, sample_mp4):
    video_id, out = _derive(env, sample_mp4)
    for name in ("audio.wav", "proxy.mp4", "source_map.json", "metadata.json"):
        assert (out.directory / name).stat().st_size > 0
    original = env.store.video_dir("p1", video_id) / "original" / "source.mp4"
    assert hashlib.sha256(original.read_bytes()).hexdigest() == hashlib.sha256(sample_mp4.read_bytes()).hexdigest()
    if os.name == "posix":
        assert stat.S_IMODE(original.stat().st_mode) == 0o444
    assert out.metadata.audio.sample_rate == 16000 and out.metadata.audio.channels == 1
    assert out.source_map.frame_timing.preserved


def test_artifacts_round_trip_through_store(env, sample_mp4):
    video_id, _ = _derive(env, sample_mp4)
    assert env.store.derived_exists("p1", video_id)
    assert env.store.read_source_map("p1", video_id).source_sha256 == env.store.read_record("p1", video_id).sha256


def test_second_derive_without_replace_refuses(env, sample_mp4):
    from backend.services.media.errors import DerivedMediaExists
    video_id, _ = _derive(env, sample_mp4)
    with pytest.raises(DerivedMediaExists):
        generate_derived_media(env.store, "p1", video_id, ingest_cfg=env.ingest_cfg)


def test_failed_derive_leaves_no_staging(env, sample_mp4):
    from backend.services.media.errors import SourceModified
    video_id = upload(env, sample_mp4).json()["video_id"]
    original = env.store.video_dir("p1", video_id) / "original" / "source.mp4"
    os.chmod(original, 0o644)
    with original.open("ab") as h:
        h.write(b"tamper")
    with pytest.raises(SourceModified):
        generate_derived_media(env.store, "p1", video_id, ingest_cfg=env.ingest_cfg)
    media = env.store.video_dir("p1", video_id)
    assert not [p for p in media.iterdir() if p.name.startswith("derived")]


def test_audio_start_offset_is_measured(env, tmp_path):
    p = make_video(tmp_path / "late.mp4", seconds=4, audio_delay=1.5)
    _, out = _derive(env, p)
    assert 1400 <= out.source_map.audio_wav.offset_ms <= 1600


def test_rotated_video_proxy_is_upright(env, sample_mp4, tmp_path):
    import subprocess
    rot = tmp_path / "rot.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-display_rotation", "90", "-i", str(sample_mp4),
                    "-c", "copy", str(rot)], check=True)
    _, out = _derive(env, rot)
    g = out.source_map.proxy_geometry
    assert g.height > g.width and g.rotation_applied == 90


# ---- audio timeline (decision 0013) -------------------------------------------------------------------
# Every clip shows a white frame at the instant of every click, so audio is checked against the video's own
# timestamps. Clicks are 20 s apart, starting at 10 s.
TOLERANCE_MS = 10
CONTAINERS = [(".mp4", "aac"), (".mkv", "flac")]
MANY_SHORT = "gte(t,12)*lt(t,48)*between(mod(t,2),1,1.0199)"  # 18 dropouts of 20 ms
ONE_LONG = "between(t,20,21.9999)"


def make_click_video(path, *, drop=None, seconds=60, audio_delay=0.0, video_delay=0.0, acodec="aac", extra=None):
    """``drop`` is an FFmpeg expression in audio time; samples where it is true are removed, not silenced."""
    chain = "asetnsamples=48"  # small frames, so that aselect cuts with 1 ms precision
    if drop:
        chain += f",aselect='not({drop})'"
    if extra:
        chain += f",{extra}"
    lag = audio_delay - video_delay
    run_ffmpeg("-itsoffset", str(video_delay), "-f", "lavfi", "-i",
               f"color=black:s=64x64:r=10:d={seconds},"
               "drawbox=c=white:t=fill:enable='between(mod(t,20),9.95,10.05)'",
               "-itsoffset", str(audio_delay), "-f", "lavfi", "-i",
               f"aevalsrc='if(between(mod(t+{lag},20),10,10.01),0.9*sin(2*PI*1000*t),0)':s=48000:d={seconds}",
               "-map", "0:v", "-map", "1:a", "-af", chain,
               "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", acodec, str(path))
    return path


def flash_times_ms(path):
    log = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-copyts", "-i", str(path), "-map", "0:v",
                          "-vf", "showinfo", "-f", "null", "-"], check=True, capture_output=True, text=True).stderr
    frames = re.findall(r"pts_time:\s*(-?[\d.]+).*?mean:\[(\d+)", log)
    return [float(time) * 1000 for time, brightness in frames if int(brightness) > 150]


def read_samples(wav_path):
    with wave.open(str(wav_path)) as wav:
        return array.array("h", wav.readframes(wav.getnframes()))


def click_times_ms(wav_path, offset_ms):
    """Clicks in a WAV, mapped to the source timeline."""
    samples = read_samples(wav_path)
    threshold = max(samples) * 0.4
    assert threshold > 1000, "the clicks are missing from audio.wav"
    times, i = [], 0
    while i < len(samples):
        if samples[i] > threshold:
            times.append(i / 16 + offset_ms)
            i += 16_000
        else:
            i += 1
    return times


def click_errors_ms(clip, out, expected_clicks):
    clicks = click_times_ms(out.directory / "audio.wav", out.source_map.audio_wav.offset_ms)
    flashes = flash_times_ms(clip)
    assert len(clicks) == len(flashes) == expected_clicks
    return [click - flash for click, flash in zip(clicks, flashes, strict=True)]


def extract_audio(clip, demuxer, wav_path, *, filtered=True):
    """Run only the audio.wav command, exactly as derive_media builds it."""
    argv = derive_plan.build_audio_argv("ffmpeg", clip, demuxer, 1, wav_path, DeriveConfig())
    if not filtered:
        at = argv.index("-af")
        argv = argv[:at] + argv[at + 2:]
    subprocess.run(argv, check=True)
    return wav_path


def warning_codes(out):
    return [w.code for w in out.source_map.warnings]


@pytest.mark.parametrize(("suffix", "acodec"), CONTAINERS)
@pytest.mark.parametrize("dropout_ms", [20, 100, 500, 2000])
def test_dropout_does_not_shift_later_audio(env, tmp_path, suffix, acodec, dropout_ms):
    drop = f"between(t,100,{100 + dropout_ms / 1000 - 0.0001})"
    clip = make_click_video(tmp_path / f"gap{suffix}", drop=drop, seconds=300, acodec=acodec)
    _, out = _derive(env, clip)
    assert max(map(abs, click_errors_ms(clip, out, 15))) <= TOLERANCE_MS
    assert warning_codes(out) == []


@pytest.mark.parametrize(("suffix", "acodec"), CONTAINERS)
def test_many_short_dropouts_do_not_add_up(env, tmp_path, suffix, acodec):
    clip = make_click_video(tmp_path / f"many{suffix}", drop=MANY_SHORT, acodec=acodec)
    _, out = _derive(env, clip)
    assert max(map(abs, click_errors_ms(clip, out, 3))) <= TOLERANCE_MS
    assert warning_codes(out) == []


@pytest.mark.parametrize(("suffix", "acodec"), CONTAINERS)
@pytest.mark.parametrize("delays", [{"audio_delay": 1.5}, {"video_delay": 0.3}], ids=["audio-late", "video-late"])
def test_dropout_with_different_start_times(env, tmp_path, suffix, acodec, delays):
    clip = make_click_video(tmp_path / f"late{suffix}", drop=ONE_LONG, acodec=acodec, **delays)
    _, out = _derive(env, clip)
    assert max(map(abs, click_errors_ms(clip, out, 3))) <= TOLERANCE_MS
    assert warning_codes(out) == []


def test_dropout_in_a_clip_trimmed_without_reencoding(env, tmp_path):
    """The audio begins before 0. FFmpeg 4.4 reports a negative start, 9.1 reports 0; both must line up."""
    full = make_click_video(tmp_path / "full.mkv", drop=ONE_LONG, acodec="flac")
    clip = tmp_path / "trimmed.mkv"
    run_ffmpeg("-ss", "0.4", "-i", str(full), "-c", "copy", "-avoid_negative_ts", "disabled", str(clip))
    _, out = _derive(env, clip)
    assert max(map(abs, click_errors_ms(clip, out, 3))) <= TOLERANCE_MS
    assert warning_codes(out) == []


def test_opus_keeps_a_constant_offset(env, tmp_path):
    """Opus has a small constant offset of its own; a dropout must not add to it."""
    clip = make_click_video(tmp_path / "opus.mkv", drop=ONE_LONG, acodec="libopus")
    _, out = _derive(env, clip)
    errors = click_errors_ms(clip, out, 3)
    assert max(errors) - min(errors) <= TOLERANCE_MS
    assert max(map(abs, errors)) <= 25


def test_overlapping_timestamps_do_not_shift_later_audio(env, tmp_path):
    """Without the filter the proxy's AAC track cannot even be written: its timestamps go backwards."""
    clip = make_click_video(tmp_path / "overlap.mkv", acodec="flac", extra="asetpts='PTS-gte(T,40)*0.5/TB'")
    _, out = _derive(env, clip)
    before, middle, after = click_errors_ms(clip, out, 3)
    assert max(abs(before), abs(middle)) <= TOLERANCE_MS
    assert after == pytest.approx(-500, abs=TOLERANCE_MS)  # stamped 500 ms early in the source itself
    assert warning_codes(out) == []


@pytest.mark.parametrize("delay", [0.0, 1.5])
def test_proxy_audio_has_no_holes(env, tmp_path, delay):
    """Decoded back to back, as a player that ignores audio timestamps would, the proxy stays in sync."""
    clip = make_click_video(tmp_path / "gap.mp4", drop=ONE_LONG, audio_delay=delay)
    _, out = _derive(env, clip)
    proxy, wav = out.directory / "proxy.mp4", tmp_path / "proxy.wav"
    run_ffmpeg("-i", str(proxy), "-map", "0:a", "-ac", "1", "-ar", "16000", str(wav))
    clicks = click_times_ms(wav, out.metadata.proxy.audio.start_time_ms)
    assert clicks == pytest.approx(flash_times_ms(proxy), abs=TOLERANCE_MS)


@pytest.mark.parametrize(("suffix", "acodec"), CONTAINERS)
def test_filter_leaves_intact_audio_unchanged(tmp_path, suffix, acodec):
    clip = make_click_video(tmp_path / f"intact{suffix}", acodec=acodec)
    demuxer = "mov" if suffix == ".mp4" else "matroska"
    filtered = extract_audio(clip, demuxer, tmp_path / "with.wav")
    plain = extract_audio(clip, demuxer, tmp_path / "without.wav", filtered=False)
    assert read_samples(filtered) == read_samples(plain)


def test_shifted_audio_is_reported(env, tmp_path, monkeypatch):
    """With the old extraction, 100 ms lost from 60 s passes the 1% hard limit; the end check reveals it."""
    clip = make_click_video(tmp_path / "small.mp4", drop="between(t,20,20.0999)")
    monkeypatch.setattr(derive_plan, "AUDIO_TIMELINE_FILTER", "anull")
    _, out = _derive(env, clip)
    assert warning_codes(out) == ["AUDIO_TIMELINE_MISMATCH"]
    assert [w.code for w in out.metadata.warnings] == ["AUDIO_TIMELINE_MISMATCH"]


def test_dropout_as_long_as_the_late_start_is_reported(env, tmp_path, monkeypatch):
    """The two cancel out if only the container's durations are compared."""
    clip = make_click_video(tmp_path / "equal.mp4", drop="between(t,20,21.4999)", audio_delay=1.5)
    monkeypatch.setattr(derive_plan, "AUDIO_TIMELINE_FILTER", "anull")
    _, out = _derive(env, clip)
    assert warning_codes(out) == ["AUDIO_TIMELINE_MISMATCH"]


def test_audio_end_is_found_when_audio_stops_early(env, tmp_path):
    """No audio in the last 30 s: the tail read finds nothing, so the whole stream is read."""
    clip = tmp_path / "short.mp4"
    run_ffmpeg("-f", "lavfi", "-i", "testsrc2=size=64x64:rate=10:duration=60",
               "-f", "lavfi", "-i", "sine=sample_rate=48000:duration=10",
               "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(clip))
    end = verify.measure_audio_end_ms(clip, "mov", 1, duration_ms=60_000, ingest_cfg=env.ingest_cfg)
    assert end == pytest.approx(10_000, abs=50)


def test_audio_end_check_uses_the_configured_tolerance():
    cfg = DeriveConfig(audio_end_tolerance_ms=50)
    assert verify.check_audio_end(10_000, 9_950, cfg) is None
    assert verify.check_audio_end(10_000, 10_050, cfg) is None
    assert verify.check_audio_end(10_000, 9_949, cfg).code == "AUDIO_TIMELINE_MISMATCH"
    assert verify.check_audio_end(10_000, 10_051, cfg).code == "AUDIO_TIMELINE_MISMATCH"


def test_unmeasurable_audio_end_is_reported_not_hidden(env, sample_mp4, monkeypatch):
    monkeypatch.setattr(derive, "measure_audio_end_ms", lambda *args, **kwargs: None)
    _, out = _derive(env, sample_mp4)
    assert warning_codes(out) == ["AUDIO_TIMELINE_UNVERIFIED"]


# ---- frames hidden by the container (decision 0015) -----------------------------------------------------
def hide_last_frame(path):
    """Shorten the video's MP4 edit list by 1.5 frames of 30 fps, as OBS Studio does when a recording ends."""
    data = bytearray(path.read_bytes())
    at = data.index(b"elst")  # the video track comes first
    version, entries = data[at + 4], struct.unpack(">I", data[at + 8:at + 12])[0]
    assert (version, entries) == (0, 1)
    movie = data.index(b"mvhd")
    assert data[movie + 4] == 0
    ticks_per_second = struct.unpack(">I", data[movie + 16:movie + 20])[0]  # differs between FFmpeg versions
    length = struct.unpack(">I", data[at + 12:at + 16])[0]
    data[at + 12:at + 16] = struct.pack(">I", length - ticks_per_second // 20)
    path.write_bytes(data)
    return path


def probed_video(env, video_id):
    return env.store.read_metadata("p1", video_id).video_streams[0]


def test_recording_with_a_hidden_last_frame_is_accepted(env, tmp_path):
    clip = hide_last_frame(make_video(tmp_path / "obs.mp4", seconds=6))
    video_id, out = _derive(env, clip)
    video = probed_video(env, video_id)
    assert (video.nb_frames, video.packet_scan.discarded_packets) == (180, 1)
    assert out.metadata.proxy.nb_frames == 179
    assert out.source_map.frame_timing.preserved and out.source_map.frame_timing.frame_count_equal


def test_mp4_trimmed_at_the_start_is_accepted_and_lines_up(env, tmp_path):
    full = make_click_video(tmp_path / "full.mp4")
    clip = tmp_path / "trimmed.mp4"
    run_ffmpeg("-ss", "3.2", "-i", str(full), "-c", "copy", str(clip))
    video_id, out = _derive(env, clip)
    assert probed_video(env, video_id).packet_scan.discarded_packets > 0
    assert out.source_map.frame_timing.preserved
    assert max(map(abs, click_errors_ms(clip, out, 3))) <= TOLERANCE_MS


def test_proxy_that_really_lost_a_frame_is_still_rejected(env, tmp_path, monkeypatch):
    build = derive.build_proxy_argv

    def losing_one_frame(*args):
        argv = build(*args)
        at = argv.index("-vf") + 1
        argv[at] += ",select='not(eq(n,50))'"
        return argv

    monkeypatch.setattr(derive, "build_proxy_argv", losing_one_frame)
    clip = hide_last_frame(make_video(tmp_path / "obs.mp4", seconds=6))
    with pytest.raises(OutputInvalid, match="178 frames"):
        _derive(env, clip)


def test_entries_from_the_old_derive_version_are_rebuilt(env, sample_mp4, monkeypatch):
    video_id = upload(env, sample_mp4).json()["video_id"]
    service = CachedMediaService(env.store, env.ingest_cfg)
    with monkeypatch.context() as old:
        old.setattr(cache_key, "DERIVE_STAGE_VERSION", "1")
        assert service.derived("p1", video_id).hit is False
        assert service.derived("p1", video_id).hit is True
    assert service.derived("p1", video_id).hit is False
    assert service.derived("p1", video_id).hit is True
