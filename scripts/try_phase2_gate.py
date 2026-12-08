"""Run Phase 2 Steps 1, 2, and 3 (Completion Gate) without caching.

Usage:
    # Auto-generate a 4s sample lecture video with FFmpeg:
    python scripts/try_phase2_gate.py

    # Or test with your own lecture file:
    python scripts/try_phase2_gate.py "C:\\path\\to\\lecture.mp4"
"""

from __future__ import annotations

from pathlib import Path
import sys

# Ensure the repository root (ReFrame-full/) is on sys.path when run directly from scripts/
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import hashlib
import os
import shutil
import stat
import subprocess
import tempfile
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.services.media.config import DeriveConfig, IngestConfig
from backend.services.media.derive import generate_derived_media
from backend.services.media.routes import create_media_router
from backend.services.media.service import MediaIngestService
from backend.services.media.store import MediaStore


def resolve_media_tools() -> tuple[str, str]:
    """Locate ffmpeg and ffprobe via REFRAME_* env vars or system PATH."""
    ffmpeg_bin = os.environ.get("REFRAME_FFMPEG") or shutil.which("ffmpeg")
    ffprobe_bin = os.environ.get("REFRAME_FFPROBE") or shutil.which("ffprobe")
    if not ffmpeg_bin or not ffprobe_bin:
        raise RuntimeError(
            "FFmpeg and FFprobe are required but were not found on PATH. "
            "Set REFRAME_FFMPEG and REFRAME_FFPROBE or add them to PATH."
        )
    return ffmpeg_bin, ffprobe_bin


def sha256_file(path: Path) -> str:
    """Compute lowercase hex SHA-256 digest of a file."""
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def create_sample_lecture(output_path: Path) -> None:
    """Generate a 4-second 1280x720 H.264 + 48 kHz AAC lecture clip using FFmpeg."""
    ffmpeg_bin, _ = resolve_media_tools()
    argv = [
        ffmpeg_bin,
        "-nostdin",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "testsrc=size=1280x720:rate=30:duration=4",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:sample_rate=48000:duration=4",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        str(output_path),
    ]
    subprocess.run(argv, check=True, capture_output=True)


def main(input_video: Path | None = None) -> None:
    resolve_media_tools()

    with tempfile.TemporaryDirectory(prefix="reframe_steps1_3_", ignore_cleanup_errors=True) as tmp_dir:
        workspace = Path(tmp_dir)

        if input_video is None:
            input_video = workspace / "sample_lecture.mp4"
            print("[Step 0] Generating 4s sample lecture video via FFmpeg...")
            create_sample_lecture(input_video)
        else:
            if not input_video.is_file():
                raise FileNotFoundError(f"Input video not found: {input_video}")
            print(f"[Step 0] Using provided lecture video: {input_video}")

        expected_sha256 = sha256_file(input_video)
        projects_root = workspace / "projects"
        project_id = "cs101-lecture"
        (projects_root / project_id).mkdir(parents=True, exist_ok=True)

        ingest_cfg = IngestConfig()
        derive_cfg = DeriveConfig()
        store = MediaStore(projects_root)
        service = MediaIngestService(ingest_cfg, store)

        app = FastAPI()
        app.include_router(create_media_router(lambda: service))
        client = TestClient(app)

        # --- Step 1: Upload and Validate ---
        print("[Step 1] Uploading lecture via POST /projects/{project_id}/videos...")
        with input_video.open("rb") as f:
            upload_resp = client.post(
                f"/projects/{project_id}/videos",
                files={"file": (input_video.name, f, "video/mp4")},
            )
        assert upload_resp.status_code in (200, 201), (
            f"Upload failed ({upload_resp.status_code}): {upload_resp.text}"
        )
        video_id: str = upload_resp.json()["video_id"]
        print(f"         Upload accepted -> video_id={video_id}")

        # --- Step 2: Inspect ProbeReport v3 ---
        print("[Step 2] Reading ProbeReport v3...")
        report = store.read_metadata(project_id, video_id)
        assert report.schema_version == 3
        print(
            f"         ProbeReport v3 valid: duration={report.duration_ms} ms, "
            f"video_stream={report.selected_video_index}, audio_stream={report.selected_audio_index}"
        )

        # Snapshot original file inside <video_dir>/original/ before running derivation
        original_dir = store.video_dir(project_id, video_id) / "original"
        originals = [p for p in original_dir.iterdir() if p.is_file()]
        assert len(originals) == 1, f"Expected 1 original file in {original_dir}, found {originals}"
        original_path = originals[0]

        stat_before = original_path.stat()
        sha_before = sha256_file(original_path)
        assert sha_before == expected_sha256

        # --- Step 3: Generate Derived Media (No Caching) ---
        print("[Step 3] Running generate_derived_media (audio.wav, proxy.mp4, source_map.json, metadata.json)...")
        t0 = time.perf_counter()
        result = generate_derived_media(
            store,
            project_id,
            video_id,
            ingest_cfg=ingest_cfg,
            derive_cfg=derive_cfg,
        )
        elapsed = time.perf_counter() - t0

        assert store.derived_exists(project_id, video_id), "MediaStore.derived_exists returned False"
        for file_name in ("audio.wav", "proxy.mp4", "source_map.json", "metadata.json"):
            artifact = result.directory / file_name
            assert artifact.is_file() and artifact.stat().st_size > 0, f"Missing or empty: {artifact}"

        persisted_meta = store.read_derived_metadata(project_id, video_id)
        persisted_map = store.read_source_map(project_id, video_id)
        assert persisted_meta.schema_version == 1
        assert persisted_map.schema_version == 1
        assert persisted_map.source_sha256 == sha_before

        # --- Verify Original File Immutability ---
        stat_after = original_path.stat()
        sha_after = sha256_file(original_path)
        assert sha_after == sha_before, "Original file SHA-256 changed!"
        assert stat_after.st_mtime_ns == stat_before.st_mtime_ns, "Original file mtime changed!"
        assert stat_after.st_size == stat_before.st_size, "Original file size changed!"
        if os.name == "posix":
            assert stat.S_IMODE(stat_after.st_mode) == 0o444
        else:
            assert not os.access(original_path, os.W_OK), "Original file is no longer read-only!"

        print(f"         Completed in {elapsed:.2f}s:")
        if persisted_meta.audio is not None:
            print(
                f"           audio.wav  : {persisted_meta.audio.sample_rate} Hz, "
                f"{persisted_meta.audio.channels} ch, {persisted_meta.audio.duration_ms} ms "
                f"(offset={persisted_map.audio_wav.offset_ms} ms)"
            )
        print(
            f"           proxy.mp4  : {persisted_map.proxy_geometry.width}x{persisted_map.proxy_geometry.height} "
            f"(scale_x={persisted_map.proxy_geometry.scale_x:.4f}, "
            f"offset={persisted_map.proxy_video.offset_ms} ms)"
        )
        print(f"           frame_sync : preserved={persisted_map.frame_timing.preserved}")
        print("\nPASS: Phase 2 Completion Gate (Steps 1–3) verified without modifying the original.")


if __name__ == "__main__":
    cli_path = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else None
    main(cli_path)