import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.core.manifest import load_manifest
from backend.database import db
from backend.services.projects import create_project
from backend.workers.dummy_stages import register_dummy_stages
from backend.workers.runner import StageRunner

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def data_dir(tmp_path):
    path = tmp_path / "projects"
    path.mkdir(parents=True, exist_ok=True)
    return path


@pytest.fixture
def conn(data_dir):
    connection = db.initialize(db.connect(data_dir / "editor.db"))
    yield connection
    connection.close()


@pytest.fixture
def dummy_manifest():
    return load_manifest(REPO_ROOT / "pipeline_defs" / "dummy.yaml")


@pytest.fixture
def runner(conn, data_dir, dummy_manifest):
    register_dummy_stages()
    return StageRunner(conn, dummy_manifest, data_dir)


@pytest.fixture
def project(conn, data_dir):
    return create_project(conn, data_dir, "Test lecture", "dummy", {"language": "ar"})
