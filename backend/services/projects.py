import json
import sqlite3
from pathlib import Path
from typing import Any

from backend.core.artifact_store import utc_now_iso
from backend.core.errors import EditorError
from backend.core.ids import new_project_id


def project_dir(data_dir: str | Path, project_id: str) -> Path:
    return Path(data_dir) / project_id


def create_project(
    conn: sqlite3.Connection,
    data_dir: str | Path,
    name: str,
    pipeline: str = "dummy",
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    project_id = new_project_id()
    created_at = utc_now_iso()
    cfg = dict(config or {})
    root = project_dir(data_dir, project_id)
    for sub in ("source", "derived", "logs", "artifacts"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    conn.execute(
        "INSERT INTO projects (id, name, pipeline, created_at) VALUES (?, ?, ?, ?)",
        (project_id, name, pipeline, created_at),
    )
    conn.commit()
    record = {
        "id": project_id,
        "name": name,
        "pipeline": pipeline,
        "created_at": created_at,
        "config": cfg,
    }
    (root / "project.json").write_text(
        json.dumps(record, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return record


def get_project(conn: sqlite3.Connection, project_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if row is None:
        raise EditorError(f"unknown project '{project_id}'")
    return row


def load_project_config(data_dir: str | Path, project_id: str) -> dict[str, Any]:
    path = project_dir(data_dir, project_id) / "project.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if isinstance(data, dict) and isinstance(data.get("config"), dict):
        return dict(data["config"])
    return {}
