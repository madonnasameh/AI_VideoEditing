from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.core import artifact_registry
from backend.core.errors import ManifestError


class StageDef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    description: str = ""
    inputs: list[str] = Field(default_factory=list)
    outputs: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    validation: list[str] = Field(default_factory=list)
    requires_approval: bool = False
    max_revisions: int = Field(default=1, ge=0)
    timeout_seconds: float = Field(default=300, gt=0)
    cache_key_fields: list[str] = Field(default_factory=list)


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    stages: list[StageDef]

    def ordered_stages(self) -> list[StageDef]:
        return list(self.stages)

    def get_stage(self, stage_id: str) -> StageDef:
        for stage in self.stages:
            if stage.id == stage_id:
                return stage
        raise ManifestError(f"unknown stage '{stage_id}' in pipeline '{self.name}'")

    def producer_for(self, artifact_type: str) -> StageDef | None:
        for stage in self.stages:
            if artifact_type in stage.outputs:
                return stage
        return None


def _validate(manifest: Manifest) -> None:
    seen_ids: set[str] = set()
    produced: dict[str, str] = {}
    for stage in manifest.stages:
        if not stage.id:
            raise ManifestError(f"pipeline '{manifest.name}' has a stage with an empty id")
        if stage.id in seen_ids:
            raise ManifestError(f"duplicate stage id '{stage.id}' in pipeline '{manifest.name}'")
        seen_ids.add(stage.id)
        if not stage.outputs:
            raise ManifestError(
                f"stage '{stage.id}' in pipeline '{manifest.name}' must declare at least one output"
            )
        for artifact_type in stage.inputs + stage.outputs:
            if not artifact_registry.is_known_artifact_type(artifact_type):
                raise ManifestError(
                    f"stage '{stage.id}' uses unknown artifact type '{artifact_type}'"
                )
        for artifact_type in stage.inputs:
            if artifact_type not in produced:
                raise ManifestError(
                    f"stage '{stage.id}' input '{artifact_type}' is not produced by an earlier stage"
                )
        for artifact_type in stage.outputs:
            if artifact_type in produced:
                raise ManifestError(
                    f"artifact type '{artifact_type}' is produced by both "
                    f"'{produced[artifact_type]}' and '{stage.id}'"
                )
            produced[artifact_type] = stage.id
    _check_cycles(manifest)


def _check_cycles(manifest: Manifest) -> None:
    producer = {}
    for stage in manifest.stages:
        for artifact_type in stage.outputs:
            producer[artifact_type] = stage.id
    deps: dict[str, set[str]] = {}
    for stage in manifest.stages:
        deps[stage.id] = {producer[t] for t in stage.inputs if t in producer}
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(stage_id: str) -> None:
        if stage_id in visited:
            return
        if stage_id in visiting:
            raise ManifestError(f"pipeline '{manifest.name}' has a cycle involving '{stage_id}'")
        visiting.add(stage_id)
        for dep in deps[stage_id]:
            visit(dep)
        visiting.discard(stage_id)
        visited.add(stage_id)

    for stage_id in deps:
        visit(stage_id)


def load_manifest(path: str | Path) -> Manifest:
    manifest_path = Path(path)
    try:
        text = manifest_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ManifestError(f"pipeline manifest not found: {manifest_path}") from None
    except OSError as exc:
        raise ManifestError(f"could not read pipeline manifest {manifest_path}: {exc}") from exc
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ManifestError(f"invalid YAML in pipeline manifest {manifest_path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ManifestError(
            f"pipeline manifest {manifest_path} must be a mapping with name and stages"
        )
    try:
        manifest = Manifest.model_validate(raw)
    except ValidationError as exc:
        raise ManifestError(f"invalid pipeline manifest {manifest_path}: {exc}") from exc
    _validate(manifest)
    return manifest
