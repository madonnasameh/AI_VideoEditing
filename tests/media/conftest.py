"""Shared fixtures: tiny synthetic videos generated with FFmpeg (skipped when FFmpeg is missing)."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.services.media.config import DeriveConfig, IngestConfig
from backend.services.media.routes import create_media_router
from backend.services.media.service import MediaIngestService
from backend.services.media.store import MediaStore

HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="ffmpeg/ffprobe not installed")


def run_ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *args], check=True)


def make_video(path: Path, *, size="640x360", rate="30", seconds=3, audio_delay: float | None = None,
               vcodec="libx264", acodec="aac") -> Path:
    inputs = ["-f", "lavfi", "-i", f"testsrc2=size={size}:rate={rate}:duration={seconds}"]
    if audio_delay:
        inputs += ["-itsoffset", str(audio_delay)]
    inputs += ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=44100:duration={seconds}"]
    vopts = ["-c:v", vcodec] + (["-pix_fmt", "yuv420p"] if vcodec == "libx264" else [])
    run_ffmpeg(*inputs, "-map", "0:v", "-map", "1:a", *vopts, "-c:a", acodec, str(path))
    return path


@pytest.fixture(scope="session")
def sample_mp4(tmp_path_factory) -> Path:
    if not HAVE_FFMPEG:
        pytest.skip("ffmpeg not installed")
    return make_video(tmp_path_factory.mktemp("media") / "sample.mp4")


@pytest.fixture
def env(tmp_path):
    """A store, service and HTTP client over an empty project called ``p1``."""
    root = tmp_path / "projects"
    (root / "p1").mkdir(parents=True)
    ingest_cfg, derive_cfg = IngestConfig(), DeriveConfig()
    store = MediaStore(root)
    service = MediaIngestService(ingest_cfg, store)
    app = FastAPI()
    app.include_router(create_media_router(lambda: service))
    return type("Env", (), {"store": store, "service": service, "client": TestClient(app),
                            "ingest_cfg": ingest_cfg, "derive_cfg": derive_cfg})


def upload(env, path: Path, filename: str | None = None):
    with path.open("rb") as handle:
        return env.client.post("/projects/p1/videos", files={"file": (filename or path.name, handle, "video/mp4")})
