import hashlib
import os
import stat

import pytest

from backend.services.media.derive import generate_derived_media
from tests.media.conftest import make_video, needs_ffmpeg, upload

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
