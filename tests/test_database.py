import sqlite3

import pytest

from backend.database import db
from backend.services.projects import create_project


@pytest.fixture
def conn(tmp_path):
    connection = db.initialize(db.connect(tmp_path / "editor.db"))
    yield connection
    connection.close()


def test_schema_version_and_foreign_keys(conn):
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_create_project_makes_record_and_folders(conn, tmp_path):
    project = create_project(conn, tmp_path, "Lecture", "dummy", {"language": "ar"})
    row = conn.execute("SELECT * FROM projects WHERE id = ?", (project["id"],)).fetchone()
    assert row["name"] == "Lecture"
    assert row["pipeline"] == "dummy"
    root = tmp_path / project["id"]
    assert (root / "project.json").exists()
    for sub in ("source", "derived", "logs", "artifacts"):
        assert (root / sub).is_dir()


def test_stage_run_status_constraint(conn, tmp_path):
    project = create_project(conn, tmp_path, "Lecture", "dummy")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO stage_runs (id, project_id, stage_id, status, started_at) "
            "VALUES (?, ?, ?, ?, ?)",
            ("r1", project["id"], "dummy_collect", "bogus", "now"),
        )
