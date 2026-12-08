import pytest

from tests.media.conftest import make_video, needs_ffmpeg, run_ffmpeg, upload

pytestmark = needs_ffmpeg


def test_valid_upload_is_stored_read_only_and_hashed(env, sample_mp4):
    import hashlib, os, stat
    r = upload(env, sample_mp4)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["sha256"] == hashlib.sha256(sample_mp4.read_bytes()).hexdigest()
    assert str(env.store.projects_root) not in r.text, "response must not leak filesystem paths"
    stored = env.store.video_dir("p1", body["video_id"]) / "original" / "source.mp4"
    assert stored.read_bytes() == sample_mp4.read_bytes()
    if os.name == "posix":
        assert stat.S_IMODE(stored.stat().st_mode) == 0o444
    assert env.store.read_metadata("p1", body["video_id"]).duration_ms > 2500


def test_unknown_project_404(env, sample_mp4):
    with sample_mp4.open("rb") as h:
        r = env.client.post("/projects/nope/videos", files={"file": ("a.mp4", h, "video/mp4")})
    assert r.status_code == 404


@pytest.mark.parametrize("content,filename,code", [
    (b"#EXTM3U\nhttp://evil/x.ts\n", "a.mp4", "UNSAFE_INPUT"),
    (b"just text\n" * 200, "a.mp4", "UNSAFE_INPUT"),
    (b"", "a.mp4", "MALFORMED_UPLOAD"),
])
def test_spoofed_uploads_rejected(env, tmp_path, content, filename, code):
    p = tmp_path / "x.bin"; p.write_bytes(content)
    r = upload(env, p, filename)
    assert r.json()["error"]["code"] == code
    assert not list(env.store.incoming_dir.glob("*.part")), "quarantine must be cleaned"


def test_extension_must_match_content(env, tmp_path):
    mkv = tmp_path / "a.mkv"
    run_ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=2", "-f", "lavfi", "-i", "sine=duration=2",
               "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "libopus", str(mkv))
    assert upload(env, mkv, "a.mp4").json()["error"]["code"] == "EXTENSION_MISMATCH"
    assert upload(env, mkv, "a.mkv").status_code == 201


def test_video_without_audio_rejected(env, tmp_path):
    p = tmp_path / "v.mp4"
    run_ffmpeg("-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=2", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(p))
    assert upload(env, p).json()["error"]["code"] == "MISSING_AUDIO_STREAM"


def test_truncated_file_rejected(env, sample_mp4, tmp_path):
    p = tmp_path / "t.mp4"; data = sample_mp4.read_bytes(); p.write_bytes(data[: len(data) * 6 // 10])
    assert upload(env, p).json()["error"]["code"] == "CORRUPT_MEDIA"


def test_oversized_upload_rejected(env, sample_mp4):
    from backend.services.media.config import IngestConfig, IngestLimits
    from backend.services.media.service import MediaIngestService
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.services.media.routes import create_media_router
    svc = MediaIngestService(IngestConfig(limits=IngestLimits(max_size_bytes=1000)), env.store)
    app = FastAPI(); app.include_router(create_media_router(lambda: svc))
    with sample_mp4.open("rb") as h:
        r = TestClient(app).post("/projects/p1/videos", files={"file": ("a.mp4", h, "video/mp4")})
    assert r.status_code == 413
