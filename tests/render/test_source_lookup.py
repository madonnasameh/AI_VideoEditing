"""The renderer finds its source by the identity in the plan, and by nothing else (decision 0012)."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

import pytest

from backend.core.artifact_store import ArtifactStore
from backend.services.media.consumer import MediaWorkspace
from backend.services.media.errors import VideoNotFound
from backend.services.render.config import RenderConfig
from backend.services.render.errors import SourceChangedError
from backend.services.render.models import EditPlan
from backend.services.render.plan_io import from_manual_clips
from backend.services.render.render import render_from_workspace

pytest_plugins = ("tests.fixtures.media",)

PROJECT = "demo"
FAST = RenderConfig(preset="ultrafast")
Stored = tuple[MediaWorkspace, str, EditPlan]


@pytest.fixture
def stored(tmp_path: Path, nonzero_start_time: Any) -> Stored:
    ws = MediaWorkspace(tmp_path / "projects")
    video_id = ws.ingest_file(PROJECT, nonzero_start_time.path)
    report = ws.store.read_metadata(PROJECT, video_id)
    plan = from_manual_clips([(1_500, 3_000), (4_000, 6_000)], report, plan_id="lookup")
    return ws, video_id, plan


def test_renders_the_original_that_the_plan_names(stored: Stored, tmp_path: Path):
    ws, video_id, plan = stored
    report = render_from_workspace(
        ws, PROJECT, plan, tmp_path / "cut.mp4", FAST, output_root=tmp_path
    )
    assert report.source_id == video_id
    used = Path(report.argv[report.argv.index("-i") + 1].removeprefix("file:"))
    assert used.parent.name == "original"  # not the proxy
    assert report.duration_ms == pytest.approx(3_500, abs=40)


def test_report_is_a_registered_artifact(stored: Stored, tmp_path: Path):
    ws, _, plan = stored
    report = render_from_workspace(
        ws, PROJECT, plan, tmp_path / "cut.mp4", FAST, output_root=tmp_path
    )
    store = ArtifactStore(tmp_path / "data")
    store.write(PROJECT, "render", "render_report", report)
    assert store.read(PROJECT, "render", "render_report").data == report


def test_unknown_source_is_refused(stored: Stored, tmp_path: Path):
    ws, _, plan = stored
    other = plan.model_copy(update={"source_id": "vid_" + "f" * 32})
    with pytest.raises(VideoNotFound):
        render_from_workspace(ws, PROJECT, other, tmp_path / "cut.mp4", FAST, output_root=tmp_path)


def test_plan_for_other_content_is_refused(stored: Stored, tmp_path: Path):
    ws, _, plan = stored
    other = plan.model_copy(update={"source_sha256": "b" * 64})
    with pytest.raises(SourceChangedError):
        render_from_workspace(ws, PROJECT, other, tmp_path / "cut.mp4", FAST, output_root=tmp_path)


def test_original_that_was_changed_is_refused(stored: Stored, tmp_path: Path):
    ws, video_id, plan = stored
    original = ws.cache.original_path(ws.store.read_record(PROJECT, video_id))
    os.chmod(original, stat.S_IRUSR | stat.S_IWUSR)
    data = bytearray(original.read_bytes())
    data[-1] ^= 0xFF
    original.write_bytes(data)
    with pytest.raises(SourceChangedError):
        render_from_workspace(ws, PROJECT, plan, tmp_path / "cut.mp4", FAST, output_root=tmp_path)
    assert not (tmp_path / "cut.mp4").exists()
