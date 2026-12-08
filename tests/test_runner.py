import time

import pytest

from backend.core.errors import (
    ApprovalRequired,
    ArtifactValidationError,
    RevisionLimitExceeded,
    StageTimeout,
    UpstreamMissing,
)
from backend.database import db as db_module
from backend.workers.dummy_stages import DummyResult, register_dummy_stages
from backend.workers.runner import StageRunner


def run_rows(conn, project_id, stage_id=None):
    query = "SELECT * FROM stage_runs WHERE project_id = ?"
    params = [project_id]
    if stage_id:
        query += " AND stage_id = ?"
        params.append(stage_id)
    return conn.execute(query + " ORDER BY rowid", params).fetchall()


def test_run_dummy_stage_saves_valid_artifact_with_metrics(runner, conn, project):
    result = runner.run_stage(project["id"], "dummy_collect")
    assert result.status == "completed"
    assert result.artifact_id
    record = runner.store.latest(project["id"], "dummy_collect", "dummy_source")
    assert record.data.lang == "ar"
    assert record.meta["metrics"]["duration_ms"] is not None
    assert record.meta["metrics"]["cache_hit"] is False
    row = run_rows(conn, project["id"], "dummy_collect")[0]
    assert row["status"] == "completed"
    assert row["duration_ms"] is not None
    assert row["cache_key"]


def test_second_run_is_cache_hit(runner, conn, project):
    runner.run_stage(project["id"], "dummy_collect")
    second = runner.run_stage(project["id"], "dummy_collect")
    assert second.status == "cached"
    assert second.cache_hit is True
    assert second.artifact_id
    rows = run_rows(conn, project["id"], "dummy_collect")
    assert [r["status"] for r in rows] == ["completed", "cached"]


def test_missing_upstream_raises(runner, project):
    with pytest.raises(UpstreamMissing):
        runner.run_stage(project["id"], "dummy_draft")


def test_invalid_output_fails_and_writes_no_artifact(conn, data_dir, dummy_manifest, project):
    register_dummy_stages()

    def bad_collect(ctx):
        return {"dummy_source": object()}

    bad_runner = StageRunner(
        conn,
        dummy_manifest,
        data_dir,
        implementations={"dummy_collect": bad_collect},
    )
    with pytest.raises(ArtifactValidationError):
        bad_runner.run_stage(project["id"], "dummy_collect")
    rows = run_rows(conn, project["id"], "dummy_collect")
    assert rows[-1]["status"] == "failed"
    assert rows[-1]["error"]
    assert bad_runner.store.latest(project["id"], "dummy_collect", "dummy_source") is None


def test_invalid_field_value_fails(conn, data_dir, dummy_manifest, project):
    register_dummy_stages()

    def bad_collect(ctx):
        return {"dummy_source": {"title": "t", "text": "x", "lang": "xx"}}

    bad_runner = StageRunner(
        conn, dummy_manifest, data_dir, implementations={"dummy_collect": bad_collect}
    )
    with pytest.raises(ArtifactValidationError):
        bad_runner.run_stage(project["id"], "dummy_collect")
    assert run_rows(conn, project["id"], "dummy_collect")[-1]["status"] == "failed"


def test_max_revisions_enforced(conn, data_dir, dummy_manifest, project, runner):
    runner.run_stage(project["id"], "dummy_collect")
    drafts = []
    for text in ("one", "two"):
        cfg_runner = StageRunner(conn, dummy_manifest, data_dir, config={"draft_text": text})
        drafts.append(cfg_runner.run_stage(project["id"], "dummy_draft"))
    assert [d.status for d in drafts] == ["completed", "completed"]
    blocked = StageRunner(conn, dummy_manifest, data_dir, config={"draft_text": "three"})
    with pytest.raises(RevisionLimitExceeded):
        blocked.run_stage(project["id"], "dummy_draft")


def test_timeout_marks_run_failed(conn, data_dir, dummy_manifest, project, tmp_path):
    register_dummy_stages()
    manifest = dummy_manifest.model_copy(deep=True)
    manifest.stages[0].timeout_seconds = 0.05

    def slow(ctx):
        time.sleep(0.2)
        ctx.check_deadline()
        return {"dummy_source": DummyResult(title="t", text="late")}

    slow_runner = StageRunner(conn, manifest, data_dir, implementations={"dummy_collect": slow})
    with pytest.raises(StageTimeout):
        slow_runner.run_stage(project["id"], "dummy_collect")
    rows = run_rows(conn, project["id"], "dummy_collect")
    assert rows[-1]["status"] == "failed"
    assert "timeout" in rows[-1]["error"].lower()
    assert slow_runner.store.latest(project["id"], "dummy_collect", "dummy_source") is None


class SimulatedCrash(BaseException):
    pass


def test_resume_after_interrupted_stage(conn, data_dir, dummy_manifest, project):
    register_dummy_stages()

    def crashing(ctx):
        raise SimulatedCrash("simulated crash")

    crash_runner = StageRunner(
        conn, dummy_manifest, data_dir, implementations={"dummy_collect": crashing}
    )
    with pytest.raises(SimulatedCrash):
        crash_runner.run_stage(project["id"], "dummy_collect")
    rows = run_rows(conn, project["id"], "dummy_collect")
    assert rows[-1]["status"] == "running"

    stray_dir = data_dir / project["id"] / "artifacts" / "dummy_collect"
    stray_dir.mkdir(parents=True, exist_ok=True)
    stray = stray_dir / "dummy_source.v1.json.tmp"
    stray.write_text("partial", encoding="utf-8")

    fresh = StageRunner(conn, dummy_manifest, data_dir)
    results = fresh.run_pipeline(project["id"])
    assert run_rows(conn, project["id"], "dummy_collect")[0]["status"] == "interrupted"
    assert not stray.exists()
    assert results[0].status == "completed"
    draft = fresh.store.latest(project["id"], "dummy_draft", "dummy_draft")
    assert draft is not None
    fresh.approvals.approve(project["id"], "dummy_draft", "tester")
    fresh.run_pipeline(project["id"])
    assert fresh.store.latest(project["id"], "dummy_finish", "dummy_result") is not None


def test_pipeline_stops_at_approval_gate(runner, project):
    results = runner.run_pipeline(project["id"])
    assert [r.status for r in results] == ["completed", "completed", "awaiting_approval"]
    assert results[-1].stage_id == "dummy_finish"
    with pytest.raises(ApprovalRequired):
        runner.run_stage(project["id"], "dummy_finish")


def test_recover_on_fresh_db_conn(conn, data_dir):
    # Fresh connection to the same database file sees prior state.
    runner_conn = db_module.connect(data_dir / "editor.db")
    try:
        assert runner_conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 0
    finally:
        runner_conn.close()
