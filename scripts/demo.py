from pathlib import Path

from backend.cli import show
from backend.core import config as config_module
from backend.core.manifest import load_manifest
from backend.database import db
from backend.services.approvals import ApprovalService
from backend.services.projects import create_project
from backend.workers.dummy_stages import register_dummy_stages
from backend.workers.runner import StageRunner

REPO_ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    register_dummy_stages()
    data_dir = config_module.data_dir()
    conn = db.initialize(db.connect())
    try:
        project = create_project(conn, data_dir, "Demo lecture", "dummy", {"language": "mixed"})
        runner = StageRunner(
            conn, load_manifest(REPO_ROOT / "pipeline_defs" / "dummy.yaml"), data_dir
        )
        print(f"project {project['id']}")
        for result in runner.run_pipeline(project["id"]):
            show(result)
        service = ApprovalService(conn, runner.manifest, runner.store)
        service.approve(project["id"], "dummy_transcript", "demo")
        print("approved dummy_transcript")
        for result in runner.run_pipeline(project["id"]):
            show(result)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
