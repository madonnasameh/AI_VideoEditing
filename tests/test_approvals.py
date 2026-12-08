import pytest
from fastapi.testclient import TestClient

from backend.api.main import create_app
from backend.core.errors import ApprovalRequired
from backend.workers.runner import StageRunner


def test_downstream_refuses_without_approval(runner, project):
    runner.run_stage(project["id"], "dummy_collect")
    runner.run_stage(project["id"], "dummy_draft")
    with pytest.raises(ApprovalRequired):
        runner.run_stage(project["id"], "dummy_finish")


def test_approval_allows_downstream(runner, conn, project):
    runner.run_stage(project["id"], "dummy_collect")
    runner.run_stage(project["id"], "dummy_draft")
    approval = runner.approvals.approve(project["id"], "dummy_draft", "alice")
    draft = runner.store.latest(project["id"], "dummy_draft", "dummy_draft")
    assert approval["artifact_sha256"] == draft.content_sha256
    assert approval["approved_by"] == "alice"
    result = runner.run_stage(project["id"], "dummy_finish")
    assert result.status == "completed"


def test_changed_output_invalidates_approval(conn, data_dir, dummy_manifest, project, runner):
    runner.run_stage(project["id"], "dummy_collect")
    runner.run_stage(project["id"], "dummy_draft")
    runner.approvals.approve(project["id"], "dummy_draft", "alice")

    changed = StageRunner(conn, dummy_manifest, data_dir, config={"draft_text": "new text"})
    changed.run_stage(project["id"], "dummy_draft")

    with pytest.raises(ApprovalRequired):
        changed.run_stage(project["id"], "dummy_finish")


def test_http_409_without_approval(data_dir):
    client = TestClient(create_app(data_dir))
    project = client.post("/projects", json={"name": "L", "pipeline": "dummy"}).json()
    client.post(f"/projects/{project['id']}/stages/dummy_collect/run")
    client.post(f"/projects/{project['id']}/stages/dummy_draft/run")
    response = client.post(f"/projects/{project['id']}/stages/dummy_finish/run")
    assert response.status_code == 409
