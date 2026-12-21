import argparse
import sys

from backend.core import config as config_module
from backend.core.errors import ApprovalRequired, EditorError
from backend.core.manifest import load_manifest
from backend.database import db
from backend.services.projects import create_project, get_project
from backend.workers.dummy_stages import register_dummy_stages
from backend.workers.runner import StageRunner, register_stage
from backend.workers.stages.speech import run as run_speech_stage

PIPELINE_FILES = {
    "dummy": "dummy.yaml",
    "speech": "speech.yaml",
    "lecture-edit": "lecture-edit.yaml",
}


def show(result) -> None:
    data = result.to_dict() if hasattr(result, "to_dict") else dict(result)
    line = f"{data.get('stage_id')}: {data.get('status')}"
    if data.get("cache_hit"):
        line += " (cache hit)"
    if data.get("duration_ms") is not None:
        line += f", {data.get('duration_ms')} ms"
    print(line)
    if data.get("error"):
        print(f"  {data['error']}")


def _manifest_for(pipeline: str):
    filename = PIPELINE_FILES.get(pipeline, "dummy.yaml")
    return load_manifest(config_module.repo_root() / "pipeline_defs" / filename)


def _open():
    data_dir = config_module.data_dir()
    return data_dir, db.initialize(db.connect(data_dir / "editor.db"))


def _register_stages() -> None:
    register_dummy_stages()
    register_stage("speech", run_speech_stage, impl_version="speech-v1")


def _cmd_new(args) -> int:
    _register_stages()
    data_dir, conn = _open()
    try:
        project = create_project(conn, data_dir, args.name, args.pipeline, {})
        print(project["id"])
        return 0
    finally:
        conn.close()


def _cmd_run(args) -> int:
    _register_stages()
    data_dir, conn = _open()
    try:
        row = get_project(conn, args.project_id)
        runner = StageRunner(conn, _manifest_for(row["pipeline"]), data_dir)
        if args.stage:
            try:
                show(runner.run_stage(args.project_id, args.stage))
            except ApprovalRequired as exc:
                print(f"{args.stage}: awaiting_approval")
                print(f"  {exc}")
            return 0
        for result in runner.run_pipeline(args.project_id):
            show(result)
        return 0
    finally:
        conn.close()


def _cmd_status(args) -> int:
    _, conn = _open()
    try:
        row = get_project(conn, args.project_id)
        print(f"project {row['id']}")
        print(f"name: {row['name']}")
        print(f"pipeline: {row['pipeline']}")
        print(f"created_at: {row['created_at']}")
        runs = conn.execute(
            "SELECT stage_id, status, duration_ms, cache_hit FROM stage_runs "
            "WHERE project_id = ? ORDER BY rowid",
            (args.project_id,),
        ).fetchall()
        if not runs:
            print("runs: none yet")
        else:
            print("runs:")
            for run in runs:
                suffix = " (cache hit)" if run["cache_hit"] else ""
                print(f"  {run['stage_id']}: {run['status']}{suffix}, {run['duration_ms']} ms")
        return 0
    finally:
        conn.close()


def _cmd_approve(args) -> int:
    _register_stages()
    data_dir, conn = _open()
    try:
        row = get_project(conn, args.project_id)
        runner = StageRunner(conn, _manifest_for(row["pipeline"]), data_dir)
        approval = runner.approvals.approve(args.project_id, args.stage_id, args.by)
        print(f"approved {args.stage_id} by {approval['approved_by']}")
        return 0
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lecture-editor")
    sub = parser.add_subparsers(dest="command", required=True)

    p_new = sub.add_parser("new")
    p_new.add_argument("name")
    p_new.add_argument("--pipeline", default="dummy")
    p_new.set_defaults(func=_cmd_new)

    p_run = sub.add_parser("run")
    p_run.add_argument("project_id")
    p_run.add_argument("--stage")
    p_run.set_defaults(func=_cmd_run)

    p_status = sub.add_parser("status")
    p_status.add_argument("project_id")
    p_status.set_defaults(func=_cmd_status)

    p_approve = sub.add_parser("approve")
    p_approve.add_argument("project_id")
    p_approve.add_argument("stage_id")
    p_approve.add_argument("--by", required=True)
    p_approve.set_defaults(func=_cmd_approve)

    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except EditorError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
