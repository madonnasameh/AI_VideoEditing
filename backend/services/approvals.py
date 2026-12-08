import secrets
import sqlite3
from typing import Any

from backend.core.artifact_store import ArtifactStore, utc_now_iso
from backend.core.errors import ApprovalRequired, UpstreamMissing
from backend.core.manifest import Manifest


class ApprovalService:
    def __init__(self, conn: sqlite3.Connection, manifest: Manifest, store: ArtifactStore):
        self.conn = conn
        self.manifest = manifest
        self.store = store

    def approve(self, project_id: str, stage_id: str, approved_by: str) -> dict[str, Any]:
        stage = self.manifest.get_stage(stage_id)
        approved = None
        for artifact_type in stage.outputs:
            record = self.store.latest(project_id, stage_id, artifact_type)
            if record is None:
                raise UpstreamMissing(
                    f"cannot approve stage '{stage_id}': no {artifact_type} artifact exists yet"
                )
            approval_id = "ap_" + secrets.token_hex(6)
            approved_at = utc_now_iso()
            self.conn.execute(
                "INSERT INTO approvals (id, project_id, stage_id, artifact_sha256, approved_by, approved_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    approval_id,
                    project_id,
                    stage_id,
                    record.content_sha256,
                    approved_by,
                    approved_at,
                ),
            )
            approved = {
                "id": approval_id,
                "project_id": project_id,
                "stage_id": stage_id,
                "artifact_sha256": record.content_sha256,
                "approved_by": approved_by,
                "approved_at": approved_at,
            }
        self.conn.commit()
        assert approved is not None
        return approved

    def has_approval(self, project_id: str, stage_id: str, artifact_sha256: str) -> bool:
        row = self.conn.execute(
            "SELECT id FROM approvals WHERE project_id = ? AND stage_id = ? AND artifact_sha256 = ?",
            (project_id, stage_id, artifact_sha256),
        ).fetchone()
        return row is not None

    def require_approval(self, project_id: str, stage_id: str, artifact_sha256: str) -> None:
        if not self.has_approval(project_id, stage_id, artifact_sha256):
            raise ApprovalRequired(
                f"stage '{stage_id}' output must be approved before downstream stages can run"
            )
