from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from backend.core import config as config_module
from backend.core.artifact_registry import is_known_artifact_type
from backend.core.errors import (
    ApprovalRequired,
    ArtifactValidationError,
    RevisionLimitExceeded,
    SchemaNotAvailable,
    StageNotImplemented,
    UnknownArtifactType,
    UpstreamMissing,
)
from backend.core.manifest import load_manifest
from backend.database import db
from backend.services.projects import create_project, get_project, load_project_config
from backend.workers.dummy_stages import register_dummy_stages
from backend.workers.runner import StageRunner, register_stage
from backend.workers.stages.speech import run as run_speech_stage

PIPELINE_FILES = {
    "dummy": "dummy.yaml",
    "speech": "speech.yaml",
    "lecture-edit": "lecture-edit.yaml",
}


class ProjectCreate(BaseModel):
    name: str
    pipeline: str = "dummy"
    config: dict = {}


class ApproveRequest(BaseModel):
    approved_by: str | None = None
    by: str | None = None


def _register_stages() -> None:
    register_dummy_stages()
    register_stage("speech", run_speech_stage, impl_version="speech-v1")


def create_app(data_dir: str | Path | None = None) -> FastAPI:
    _register_stages()
    app = FastAPI(title="AI Lecture Editor")

    def base_dir() -> Path:
        return Path(data_dir) if data_dir is not None else config_module.data_dir()

    def open_conn():
        return db.initialize(db.connect(base_dir() / "editor.db"))

    def manifest_for(pipeline: str):
        filename = PIPELINE_FILES.get(pipeline)
        if filename is None:
            raise HTTPException(status_code=404, detail=f"unknown pipeline '{pipeline}'")
        return load_manifest(config_module.repo_root() / "pipeline_defs" / filename)

    def project_or_404(conn, project_id: str):
        try:
            return get_project(conn, project_id)
        except Exception as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.exception_handler(ApprovalRequired)
    async def approval_handler(request: Request, exc: ApprovalRequired):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(RevisionLimitExceeded)
    async def revision_handler(request: Request, exc: RevisionLimitExceeded):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(UpstreamMissing)
    async def upstream_handler(request: Request, exc: UpstreamMissing):
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(ArtifactValidationError)
    async def validation_handler(request: Request, exc: ArtifactValidationError):
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @app.exception_handler(StageNotImplemented)
    async def not_implemented_handler(request: Request, exc: StageNotImplemented):
        return JSONResponse(status_code=501, content={"detail": str(exc)})

    @app.exception_handler(UnknownArtifactType)
    async def unknown_type_handler(request: Request, exc: UnknownArtifactType):
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(SchemaNotAvailable)
    async def schema_handler(request: Request, exc: SchemaNotAvailable):
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.post("/projects", status_code=201)
    def create(body: ProjectCreate):
        if body.pipeline not in PIPELINE_FILES:
            raise HTTPException(status_code=404, detail=f"unknown pipeline '{body.pipeline}'")
        conn = open_conn()
        try:
            return create_project(conn, base_dir(), body.name, body.pipeline, body.config)
        finally:
            conn.close()

    @app.get("/projects/{project_id}")
    def get_one(project_id: str):
        conn = open_conn()
        try:
            row = project_or_404(conn, project_id)
            result = dict(row)
            result["config"] = load_project_config(base_dir(), project_id)
            return result
        finally:
            conn.close()

    @app.post("/projects/{project_id}/stages/{stage_id}/run")
    def run_one(project_id: str, stage_id: str):
        conn = open_conn()
        try:
            row = project_or_404(conn, project_id)
            manifest = manifest_for(row["pipeline"])
            if stage_id not in {s.id for s in manifest.ordered_stages()}:
                raise HTTPException(status_code=404, detail=f"unknown stage '{stage_id}'")
            runner = StageRunner(conn, manifest, base_dir())
            return runner.run_stage(project_id, stage_id).to_dict()
        finally:
            conn.close()

    @app.post("/projects/{project_id}/stages/{stage_id}/approve")
    def approve_one(project_id: str, stage_id: str, body: ApproveRequest):
        approver = body.approved_by or body.by or "unknown"
        conn = open_conn()
        try:
            row = project_or_404(conn, project_id)
            manifest = manifest_for(row["pipeline"])
            if stage_id not in {s.id for s in manifest.ordered_stages()}:
                raise HTTPException(status_code=404, detail=f"unknown stage '{stage_id}'")
            runner = StageRunner(conn, manifest, base_dir())
            return runner.approvals.approve(project_id, stage_id, approver)
        finally:
            conn.close()

    @app.get("/projects/{project_id}/artifacts/{artifact_type}")
    def get_artifact(project_id: str, artifact_type: str):
        if not is_known_artifact_type(artifact_type):
            raise HTTPException(status_code=404, detail=f"unknown artifact type '{artifact_type}'")
        conn = open_conn()
        try:
            row = project_or_404(conn, project_id)
            manifest = manifest_for(row["pipeline"])
            producer = manifest.producer_for(artifact_type)
            if producer is None:
                raise HTTPException(
                    status_code=404,
                    detail=f"pipeline '{row['pipeline']}' produces no '{artifact_type}' artifact",
                )
            runner = StageRunner(conn, manifest, base_dir())
            record = runner.store.latest(project_id, producer.id, artifact_type)
            if record is None:
                raise HTTPException(status_code=404, detail="artifact not found")
            return {"meta": record.meta, "data": record.data.model_dump(mode="json")}
        finally:
            conn.close()

    return app


app = create_app()
