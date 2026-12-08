import pytest
from fastapi.testclient import TestClient

from backend.api.main import create_app


@pytest.fixture
def client(data_dir):
    return TestClient(create_app(data_dir))


def make_project(client, pipeline="dummy"):
    response = client.post("/projects", json={"name": "Lecture", "pipeline": pipeline})
    assert response.status_code == 201
    return response.json()


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_create_and_get_project(client):
    project = make_project(client)
    assert project["id"].startswith("p_")
    fetched = client.get(f"/projects/{project['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["name"] == "Lecture"


def test_unknown_project_is_404(client):
    assert client.get("/projects/p_missing").status_code == 404


def test_run_stage_and_get_artifact(client):
    project = make_project(client)
    run = client.post(f"/projects/{project['id']}/stages/dummy_collect/run")
    assert run.status_code == 200
    assert run.json()["status"] == "completed"

    artifact = client.get(f"/projects/{project['id']}/artifacts/dummy_source")
    assert artifact.status_code == 200
    assert artifact.json()["data"]["text"]
    assert artifact.json()["meta"]["artifact_type"] == "dummy_source"


def test_unknown_stage_and_artifact_are_404(client):
    project = make_project(client)
    assert client.post(f"/projects/{project['id']}/stages/nope/run").status_code == 404
    assert client.get(f"/projects/{project['id']}/artifacts/nope").status_code == 404
    assert client.get(f"/projects/{project['id']}/artifacts/dummy_result").status_code == 404


def test_missing_upstream_is_404(client):
    project = make_project(client)
    response = client.post(f"/projects/{project['id']}/stages/dummy_draft/run")
    assert response.status_code == 404


def test_unimplemented_stage_is_501(client):
    project = make_project(client, pipeline="lecture-edit")
    response = client.post(f"/projects/{project['id']}/stages/ingest/run")
    assert response.status_code == 501


def test_approve_flow(client):
    project = make_project(client)
    client.post(f"/projects/{project['id']}/stages/dummy_collect/run")
    client.post(f"/projects/{project['id']}/stages/dummy_draft/run")
    blocked = client.post(f"/projects/{project['id']}/stages/dummy_finish/run")
    assert blocked.status_code == 409

    approved = client.post(
        f"/projects/{project['id']}/stages/dummy_draft/approve",
        json={"approved_by": "alice"},
    )
    assert approved.status_code == 200

    finished = client.post(f"/projects/{project['id']}/stages/dummy_finish/run")
    assert finished.status_code == 200
    assert finished.json()["status"] == "completed"
