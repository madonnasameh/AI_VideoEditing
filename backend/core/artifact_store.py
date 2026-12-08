import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from backend.core import artifact_registry
from backend.core.cache import content_sha256
from backend.core.errors import (
    ArtifactIntegrityError,
    ArtifactValidationError,
)
from backend.core.ids import new_artifact_id


@dataclass
class ArtifactRecord:
    meta: dict[str, Any]
    data: BaseModel
    path: Path

    @property
    def artifact_type(self) -> str:
        return str(self.meta["artifact_type"])

    @property
    def artifact_id(self) -> str:
        return str(self.meta["artifact_id"])

    @property
    def content_sha256(self) -> str:
        return str(self.meta["content_sha256"])

    @property
    def version(self) -> int:
        return int(self.meta["version"])


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


class ArtifactStore:
    def __init__(self, data_dir: str | Path):
        self.data_dir = Path(data_dir)

    def stage_dir(self, project_id: str, stage_id: str) -> Path:
        return self.data_dir / project_id / "artifacts" / stage_id

    def artifact_path(
        self, project_id: str, stage_id: str, artifact_type: str, version: int
    ) -> Path:
        return self.stage_dir(project_id, stage_id) / f"{artifact_type}.v{version}.json"

    def validate(self, artifact_type: str, data: Any) -> BaseModel:
        model = artifact_registry.get_model(artifact_type)
        if isinstance(data, BaseModel):
            payload = data.model_dump(mode="json")
        else:
            payload = data
        try:
            return model.model_validate(payload)
        except ValidationError as exc:
            raise ArtifactValidationError(f"invalid {artifact_type} artifact: {exc}") from exc

    def data_dict(self, artifact_type: str, data: Any) -> dict[str, Any]:
        validated = self.validate(artifact_type, data)
        result = validated.model_dump(mode="json")
        if not isinstance(result, dict):
            raise ArtifactValidationError(f"invalid {artifact_type} artifact: expected an object")
        return result

    def versions(self, project_id: str, stage_id: str, artifact_type: str) -> list[int]:
        folder = self.stage_dir(project_id, stage_id)
        if not folder.exists():
            return []
        found = []
        for path in folder.glob(f"{artifact_type}.v*.json"):
            token = path.stem.rsplit(".v", 1)[-1]
            if token.isdigit():
                found.append(int(token))
        return sorted(found)

    def path_exists(self, project_id: str, stage_id: str, artifact_type: str, version: int) -> bool:
        return self.artifact_path(project_id, stage_id, artifact_type, version).exists()

    def write(
        self,
        project_id: str,
        stage_id: str,
        artifact_type: str,
        data: Any,
        upstream: list[dict[str, Any]] | None = None,
        metrics: dict[str, Any] | None = None,
    ) -> ArtifactRecord:
        payload = self.data_dict(artifact_type, data)
        folder = self.stage_dir(project_id, stage_id)
        folder.mkdir(parents=True, exist_ok=True)
        existing = self.versions(project_id, stage_id, artifact_type)
        version = (existing[-1] + 1) if existing else 1
        while self.artifact_path(project_id, stage_id, artifact_type, version).exists():
            version += 1
        meta: dict[str, Any] = {
            "artifact_id": new_artifact_id(),
            "artifact_type": artifact_type,
            "schema_version": "1",
            "project_id": project_id,
            "stage_id": stage_id,
            "version": version,
            "created_at": utc_now_iso(),
            "content_sha256": content_sha256(payload),
            "upstream": list(upstream or []),
            "metrics": {
                "duration_ms": (metrics or {}).get("duration_ms"),
                "cache_hit": bool((metrics or {}).get("cache_hit", False)),
                "peak_rss_mb": (metrics or {}).get("peak_rss_mb"),
            },
        }
        document = {"meta": meta, "data": payload}
        final_path = self.artifact_path(project_id, stage_id, artifact_type, version)
        tmp_path = final_path.with_name(final_path.name + ".tmp")
        text = json.dumps(document, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
        tmp_path.write_text(text, encoding="utf-8")
        os.replace(tmp_path, final_path)
        return ArtifactRecord(
            meta=meta, data=self.validate(artifact_type, payload), path=final_path
        )

    def read(
        self,
        project_id: str,
        stage_id: str,
        artifact_type: str,
        version: int | None = None,
    ) -> ArtifactRecord:
        if version is None:
            latest = self.latest_version(project_id, stage_id, artifact_type)
            if latest is None:
                raise FileNotFoundError(
                    f"no {artifact_type} artifact for project {project_id} stage {stage_id}"
                )
            version = latest
        path = self.artifact_path(project_id, stage_id, artifact_type, version)
        if not path.exists():
            raise FileNotFoundError(f"artifact file not found: {path}")
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ArtifactIntegrityError(f"could not read artifact {path}: {exc}") from exc
        if not isinstance(document, dict) or "meta" not in document or "data" not in document:
            raise ArtifactIntegrityError(f"artifact {path} is missing meta or data")
        meta = document["meta"]
        payload = document["data"]
        if not isinstance(meta, dict) or not isinstance(payload, dict):
            raise ArtifactIntegrityError(f"artifact {path} has invalid meta or data")
        expected = meta.get("content_sha256")
        actual = content_sha256(payload)
        if expected != actual:
            raise ArtifactIntegrityError(
                f"artifact {path} hash mismatch: expected {expected}, got {actual}"
            )
        validated = self.validate(artifact_type, payload)
        return ArtifactRecord(meta=meta, data=validated, path=path)

    def latest_version(self, project_id: str, stage_id: str, artifact_type: str) -> int | None:
        found = self.versions(project_id, stage_id, artifact_type)
        return found[-1] if found else None

    def latest(self, project_id: str, stage_id: str, artifact_type: str) -> ArtifactRecord | None:
        version = self.latest_version(project_id, stage_id, artifact_type)
        if version is None:
            return None
        return self.read(project_id, stage_id, artifact_type, version)
