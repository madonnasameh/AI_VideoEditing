"""Tests for the downstream-facing wrapper (backend.services.media.consumer)."""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from backend.services.media.consumer import MediaHandle, MediaWorkspace
from backend.services.media.errors import IngestError, InvalidIdentifier, SourceModified, VideoNotFound

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


@pytest.fixture(scope="module")
def clip(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """1.5 s, 320x180, with audio that starts 0.5 s after the video (so the audio offset is non-zero)."""
    path = tmp_path_factory.mktemp("clips") / "lecture.mp4"
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=1.5",
            "-itsoffset", "0.5", "-f", "lavfi", "-i", "sine=f=300:sample_rate=48000:duration=1",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path),
        ],
        check=True,
    )  # fmt: skip
    return path


@pytest.fixture
def workspace(tmp_path: Path) -> MediaWorkspace:
    return MediaWorkspace(tmp_path / "projects")


def test_ingest_then_media_generates_then_reuses(workspace: MediaWorkspace, clip: Path) -> None:
    video_id = workspace.ingest_file("demo", clip)
    first = workspace.media("demo", video_id)
    assert first.reused is False
    assert first.audio_path.name == "audio.wav" and first.audio_path.is_file()
    assert first.proxy_path.name == "proxy.mp4" and first.proxy_path.is_file()
    assert first.source_duration_ms > 0
    assert (first.proxy_width, first.proxy_height) == (320, 180)
    second = workspace.media("demo", video_id)
    assert second.reused is True
    assert second.cache_key_digest == first.cache_key_digest
    assert second.audio_offset_ms == first.audio_offset_ms


def test_audio_offset_is_measured_and_used_by_conversions(workspace: MediaWorkspace, clip: Path) -> None:
    media = workspace.media("demo", workspace.ingest_file("demo", clip))
    assert media.audio_offset_ms != 0  # the clip's audio starts late, so a non-trivial offset is expected
    assert media.wav_ms_to_source_ms(1000) == 1000 + media.audio_offset_ms
    assert media.source_ms_to_wav_ms(media.wav_ms_to_source_ms(1234)) == 1234
    assert media.proxy_ms_to_source_ms(40) == 40 + media.proxy_video_offset_ms
    assert media.source_ms_to_proxy_ms(media.proxy_ms_to_source_ms(40)) == 40


def test_conversions_reject_non_integer_timestamps() -> None:
    handle = _handle()
    for bad in (1.5, "10", None, True):
        with pytest.raises(TypeError):
            handle.wav_ms_to_source_ms(bad)  # type: ignore[arg-type]


def test_coordinate_conversion_round_trips() -> None:
    handle = _handle(scale_x=2 / 3, scale_y=0.5)
    sx, sy = handle.proxy_xy_to_source(640.0, 180.0)
    assert (sx, sy) == (pytest.approx(960.0), pytest.approx(360.0))
    px, py = handle.source_xy_to_proxy(sx, sy)
    assert (px, py) == (pytest.approx(640.0), pytest.approx(180.0))


def test_handle_is_immutable() -> None:
    with pytest.raises(AttributeError):
        _handle().audio_offset_ms = 5  # type: ignore[misc]


def test_corrupt_file_is_rejected_with_ingest_error(workspace: MediaWorkspace, tmp_path: Path) -> None:
    junk = tmp_path / "junk.mp4"
    junk.write_bytes(b"not a video" * 100)
    with pytest.raises(IngestError):
        workspace.ingest_file("demo", junk)


def test_missing_file_and_bad_project_id(workspace: MediaWorkspace, clip: Path, tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        workspace.ingest_file("demo", tmp_path / "nope.mp4")
    with pytest.raises(InvalidIdentifier):
        workspace.ingest_file("../escape", clip)


def test_ingest_file_refuses_to_run_inside_an_event_loop(workspace: MediaWorkspace, clip: Path) -> None:
    async def run() -> None:
        with pytest.raises(RuntimeError, match="aingest_file"):
            workspace.ingest_file("demo", clip)

    asyncio.run(run())


def test_async_ingest_path(workspace: MediaWorkspace, clip: Path) -> None:
    record = asyncio.run(workspace.aingest_file("demo", clip))
    assert record.video_id.startswith("vid_")
    assert workspace.media("demo", record.video_id).source_duration_ms > 0


def test_original_is_untouched(workspace: MediaWorkspace, clip: Path) -> None:
    before = clip.read_bytes()
    workspace.media("demo", workspace.ingest_file("demo", clip))
    assert clip.read_bytes() == before


# ---- the original, for rendering ----------------------------------------------------------------------
def _ingest(workspace: MediaWorkspace, clip: Path) -> tuple[str, str, Path]:
    """Returns ``(video_id, sha256, path of the stored original)``."""
    video_id = workspace.ingest_file("demo", clip)
    record = workspace.store.read_record("demo", video_id)
    return video_id, record.sha256, workspace.cache.original_path(record)


def _flip_one_bit(path: Path) -> None:
    """Change one bit in the middle and restore the modification time and the read-only flag."""
    before = path.stat()
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    with path.open("r+b") as handle:
        handle.seek(before.st_size // 2)
        byte = handle.read(1)[0]
        handle.seek(before.st_size // 2)
        handle.write(bytes([byte ^ 1]))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    os.chmod(path, stat.S_IREAD)
    after = path.stat()
    assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)


def test_media_gives_the_path_of_the_original(workspace: MediaWorkspace, clip: Path) -> None:
    video_id, sha256, original = _ingest(workspace, clip)
    media = workspace.media("demo", video_id)
    assert media.original_path == original
    assert hashlib.sha256(media.original_path.read_bytes()).hexdigest() == sha256


def test_handles_built_without_original_path_still_work() -> None:
    assert _handle().original_path is None


def test_intact_original_is_returned_without_deriving(workspace: MediaWorkspace, clip: Path) -> None:
    video_id, sha256, original = _ingest(workspace, clip)
    assert workspace.verify_original_for_render("demo", video_id, expected_sha256=sha256) == original
    assert not workspace.store.derived_dir("demo", video_id).exists()


def test_one_flipped_bit_is_rejected_before_any_render_starts(workspace: MediaWorkspace, clip: Path) -> None:
    video_id, sha256, original = _ingest(workspace, clip)
    _flip_one_bit(original)
    rendered: list[Path] = []
    with pytest.raises(SourceModified):
        # Stand-in for the renderer; the real one gets the same test in Phase 3.
        rendered.append(workspace.verify_original_for_render("demo", video_id, expected_sha256=sha256))
    assert rendered == []


def test_verify_original_hashes_by_default(workspace: MediaWorkspace, clip: Path) -> None:
    video_id, _, original = _ingest(workspace, clip)
    workspace.cache.verify_original("demo", video_id)
    _flip_one_bit(original)
    workspace.cache.verify_original("demo", video_id, deep=False)  # size only: cannot see the change
    with pytest.raises(SourceModified):
        workspace.cache.verify_original("demo", video_id)


def test_edit_plan_for_another_source_is_rejected(workspace: MediaWorkspace, clip: Path) -> None:
    video_id, _, _ = _ingest(workspace, clip)
    with pytest.raises(SourceModified):
        workspace.verify_original_for_render("demo", video_id, expected_sha256="0" * 64)


def test_missing_original_and_unknown_video_are_rejected(workspace: MediaWorkspace, clip: Path) -> None:
    video_id, sha256, original = _ingest(workspace, clip)
    os.chmod(original, stat.S_IRUSR | stat.S_IWUSR)
    original.unlink()
    with pytest.raises(SourceModified):
        workspace.verify_original_for_render("demo", video_id, expected_sha256=sha256)
    with pytest.raises(VideoNotFound):
        workspace.verify_original_for_render("demo", "vid_" + "0" * 32, expected_sha256=sha256)


def _handle(**overrides: float) -> MediaHandle:
    values = dict(
        project_id="p", video_id="vid_" + "0" * 32, audio_path=Path("a.wav"), proxy_path=Path("p.mp4"),
        source_duration_ms=1000, audio_offset_ms=7, proxy_video_offset_ms=0, proxy_width=640, proxy_height=360,
        scale_x=1.0, scale_y=1.0, frame_timing_preserved=True, cache_key_digest="0" * 64, reused=False,
    )  # fmt: skip
    values.update(overrides)
    return MediaHandle(**values)  # type: ignore[arg-type]
