"""The ``render`` stage in the real pipeline: approval, caching, re-runs and failures (decision 0026)."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from backend import cli
from backend.core.errors import ApprovalRequired
from backend.core.manifest import load_manifest
from backend.services.media.cache_lock import FileLock
from backend.services.media.consumer import MediaWorkspace
from backend.services.media.verify import sha256_file
from backend.services.projects import create_project
from backend.services.render import render as render_module
from backend.services.render import stage as stage_module
from backend.services.render.config import RenderConfig
from backend.services.render.errors import (
    RenderError,
    RenderFilesInUse,
    RenderInProgress,
    RenderSettingsInvalid,
    RenderToolFailed,
    SourceChangedError,
)
from backend.services.render.plan_io import from_manual_clips
from backend.services.render.stage import NON_CONTENT_FIELDS, register_render_stage
from backend.workers.runner import StageRunner

pytest_plugins = ("tests.fixtures.media",)

MANIFEST = Path(__file__).resolve().parents[2] / "pipeline_defs" / "lecture-edit.yaml"
A = [(0, 1_000), (3_000, 4_000)]
B = [(1_000, 2_500)]


class Project:
    """A project with an ingested video. Plans are written by hand, as Gate 1 asks."""

    def __init__(self, conn: sqlite3.Connection, data_dir: Path, video: Path) -> None:
        self.conn, self.data_dir = conn, data_dir
        self.id = create_project(conn, data_dir, "Gate 1", "lecture-edit")["id"]
        self.ws = MediaWorkspace(data_dir)
        self.video_id = self.ws.ingest_file(self.id, video)
        self.renders = data_dir / self.id / "renders"

    def runner(self, **settings: Any) -> StageRunner:
        config = {"render": {"preset": "ultrafast", **settings}}
        return StageRunner(self.conn, load_manifest(MANIFEST), self.data_dir, config=config)

    def plan(self, clips: list[tuple[int, int]], *, approve: bool = True) -> None:
        report = self.ws.store.read_metadata(self.id, self.video_id)
        runner = self.runner()
        plan = from_manual_clips(clips, report, plan_id="gate1")
        runner.store.write(self.id, "planning", "edit_plan", plan)
        if approve:
            runner.approvals.approve(self.id, "planning", "mariam")

    def render(self, **settings: Any) -> str:
        return self.runner(**settings).run_stage(self.id, "render").status

    def latest(self, artifact_type: str) -> Any:
        record = self.runner().store.latest(self.id, "render", artifact_type)
        return record.data if record else None

    def video(self) -> Path:
        return self.renders / self.latest("render_report").output_file

    def last_run(self) -> str:
        query = (
            "SELECT status FROM stage_runs WHERE stage_id = 'render' ORDER BY rowid DESC LIMIT 1"
        )
        return self.conn.execute(query).fetchone()["status"]

    def files(self) -> list[str]:
        """Everything in the output folder except the lock."""
        found = (path.relative_to(self.renders).as_posix() for path in self.renders.rglob("*"))
        return sorted(name.split("/", 1)[-1] for name in found if "/" in name)


@pytest.fixture
def project(conn: sqlite3.Connection, data_dir: Path, cfr_basic: Any) -> Project:
    register_render_stage()
    made = Project(conn, data_dir, cfr_basic.path)
    made.plan(A)
    return made


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """One entry for every FFmpeg render."""
    real, made = render_module.run_ffmpeg, []

    def counted(*args: Any, **kwargs: Any) -> Any:
        made.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(render_module, "run_ffmpeg", counted)
    return made


THREE_FILES = ["output.mp4", "output.render_report.json", "output.time_map.json"]


# ---- success and caching -----------------------------------------------------------------------
def test_approved_plan_becomes_a_video_and_two_artifacts(project: Project, calls: list[int]):
    assert project.render() == "completed"
    report, time_map = project.latest("render_report"), project.latest("time_map")
    assert report.output_sha256 == time_map.output_sha256 == sha256_file(project.video())
    assert report.duration_ms == pytest.approx(2_000, abs=40)
    assert project.files() == THREE_FILES
    assert project.render() == "cached"
    assert len(calls) == 1


def test_plan_without_approval_is_not_rendered(project: Project, calls: list[int]):
    project.plan(B, approve=False)
    with pytest.raises(ApprovalRequired):
        project.render()
    assert calls == []


def test_returning_to_an_earlier_plan_gives_its_own_video(project: Project, calls: list[int]):
    project.render()
    first = project.latest("render_report")
    project.plan(B)
    assert project.render() == "completed"
    assert project.latest("render_report").output_sha256 != first.output_sha256
    project.plan(A)
    assert project.render() == "completed"
    assert project.latest("render_report") == first
    assert len(calls) == 2  # the finished file of the first plan was found and used


def test_changed_settings_render_again_but_timeouts_do_not(project: Project, calls: list[int]):
    project.render()
    assert project.render(timeout_floor_s=99, stderr_tail_lines=5) == "cached"
    assert project.render(crf=35) == "completed"
    assert len(calls) == 2


def test_other_ffmpeg_version_renders_again(
    project: Project, calls: list[int], monkeypatch: pytest.MonkeyPatch
):
    project.render()
    monkeypatch.setattr(stage_module, "tool_version", lambda tool: "99.0")
    assert project.render() == "completed"
    assert len(calls) == 2


def test_unreadable_ffmpeg_version_stops_the_stage(
    project: Project, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(stage_module, "tool_version", lambda tool: None)
    with pytest.raises(RenderError, match="version"):
        project.render()


def damage(path: Path) -> None:
    data = bytearray(path.read_bytes())
    data[len(data) // 2] ^= 0xFF  # same size
    path.write_bytes(data)


@pytest.mark.parametrize("change", [Path.unlink, damage], ids=["deleted", "damaged"])
def test_lost_video_is_rendered_again(
    project: Project, calls: list[int], change: Callable[[Path], None]
):
    project.render()
    change(project.video())
    assert project.render() == "completed"
    assert project.latest("render_report").output_sha256 == sha256_file(project.video())
    assert len(calls) == 2
    assert project.files() == THREE_FILES


def test_cache_facts_match_the_manifest(project: Project):
    stage = load_manifest(MANIFEST).get_stage("render")
    ctx = stage_module.StageContext(
        project.id,
        stage,
        {"edit_plan": project.runner().store.latest(project.id, "planning", "edit_plan").data},
        {},
        data_dir=project.data_dir,
    )
    facts = stage_module.cache_facts(ctx)
    assert sorted(facts) == sorted(stage.cache_key_fields)
    assert None not in facts.values()
    assert set(RenderConfig.model_fields) >= NON_CONTENT_FIELDS
    assert not NON_CONTENT_FIELDS & facts["render_config"].keys()
    assert RenderConfig().timeout_cap_s == stage.timeout_seconds


# ---- failures, interruptions and re-runs -------------------------------------------------------
def fail(argv: list[str], **_: Any) -> None:
    raise RenderToolFailed(argv, 1, "boom")


def interrupt(*_: Any, **__: Any) -> None:
    raise KeyboardInterrupt


def test_failure_is_saved_but_never_an_artifact(project: Project, monkeypatch: pytest.MonkeyPatch):
    with monkeypatch.context() as patch:
        patch.setattr(render_module, "run_ffmpeg", fail)
        with pytest.raises(RenderToolFailed):
            project.render()
    assert project.last_run() == "failed"
    assert project.latest("render_report") is None
    assert project.files() == ["output.render_report.json"]
    (saved,) = project.renders.glob("*/output.render_report.json")
    assert json.loads(saved.read_text("utf-8"))["error"]["code"] == "RENDER_TOOL_FAILED"
    assert project.render() == "completed"
    assert project.files() == THREE_FILES


def test_interrupted_render_leaves_nothing_and_runs_again(
    project: Project, monkeypatch: pytest.MonkeyPatch
):
    with monkeypatch.context() as patch:
        patch.setattr(render_module, "verify_output", interrupt)
        with pytest.raises(KeyboardInterrupt):
            project.render()
    assert [path.name for path in project.renders.iterdir()] == [".lock"]
    assert project.render() == "completed"


def test_what_a_killed_render_leaves_is_removed(project: Project):
    project.render()
    folder = project.video().parent
    damage(project.video())
    for name in (".render-abc", ".old-abc"):
        parent = folder if name.startswith(".render") else project.renders
        (parent / name).mkdir()
        (parent / name / "output.mp4").write_bytes(b"half")
    other = project.renders / ("f" * 16) / ".render-def"  # of another plan
    other.mkdir(parents=True)
    assert project.render() == "completed"
    assert project.files() == THREE_FILES


def test_crash_after_the_video_was_published(
    project: Project, calls: list[int], monkeypatch: pytest.MonkeyPatch
):
    with monkeypatch.context() as patch:
        patch.setattr(stage_module, "load_time_map", interrupt)
        with pytest.raises(KeyboardInterrupt):
            project.render()
    assert project.latest("render_report") is None
    assert project.render() == "completed"
    assert len(calls) == 1  # the finished video was used


def test_second_render_of_a_project_is_refused(project: Project):
    project.renders.mkdir()
    with FileLock(project.renders / ".lock"), pytest.raises(RenderInProgress):
        project.render()
    assert project.render() == "completed"


def test_old_render_in_use_is_kept(project: Project, monkeypatch: pytest.MonkeyPatch):
    project.render()
    damage(project.video())
    before = sha256_file(project.video())

    def in_use(*_: Any) -> None:
        raise PermissionError("in use")

    monkeypatch.setattr(stage_module.os, "replace", in_use)
    with pytest.raises(RenderFilesInUse, match="close the video"):
        project.render()
    assert sha256_file(project.video()) == before


def test_changed_original_is_refused(project: Project):
    ws = project.ws
    original = ws.cache.original_path(ws.store.read_record(project.id, project.video_id))
    os.chmod(original, stat.S_IRUSR | stat.S_IWUSR)
    damage(original)
    with pytest.raises(SourceChangedError):
        project.render()
    (saved,) = project.renders.glob("*/output.render_report.json")
    assert json.loads(saved.read_text("utf-8"))["error"]["code"] == "SOURCE_CHANGED"


# ---- settings and entry points -----------------------------------------------------------------
@pytest.mark.parametrize(
    "settings",
    [{"ffmpeg_path": "/tmp/evil"}, {"ffprobe_path": "x"}, {"crf": 99}, {"unknown": 1}],
    ids=["ffmpeg", "ffprobe", "range", "unknown"],
)
def test_bad_or_unsafe_settings_are_refused(project: Project, settings: dict[str, Any]):
    with pytest.raises(RenderSettingsInvalid):
        project.render(**settings)
    assert not project.renders.exists()


def test_from_the_command_line(
    project: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setenv("LECTURE_EDITOR_DATA_DIR", str(project.data_dir))
    assert cli.main(["run", project.id, "--stage", "render"]) == 0
    assert "render: completed" in capsys.readouterr().out
    # Phase 2 errors must reach the user as a message, not as a traceback.
    (project.data_dir / project.id / "media" / project.video_id / "metadata.json").unlink()
    assert cli.main(["run", project.id, "--stage", "render"]) == 1
    assert "Video not found" in capsys.readouterr().err
