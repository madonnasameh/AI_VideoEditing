from backend.services.media.cache_service import CachedMediaService
from backend.services.media.config import DeriveConfig
from tests.media.conftest import needs_ffmpeg, upload

pytestmark = needs_ffmpeg


def test_hit_then_regenerate_on_config_change_and_tamper(env, sample_mp4):
    video_id = upload(env, sample_mp4).json()["video_id"]
    cs = CachedMediaService(env.store, env.ingest_cfg)
    assert cs.derived("p1", video_id).hit is False
    assert cs.derived("p1", video_id).hit is True

    other = CachedMediaService(env.store, env.ingest_cfg, derive_cfg=DeriveConfig(proxy_crf=30))
    assert other.derived("p1", video_id).hit is False, "changed config must not reuse the old entry"

    cs = CachedMediaService(env.store, env.ingest_cfg, derive_cfg=DeriveConfig(proxy_crf=30))
    (env.store.derived_dir("p1", video_id) / "audio.wav").write_bytes(b"x" * 5000)
    result = cs.derived("p1", video_id)
    assert result.hit is False and result.audio_path.stat().st_size > 5000
