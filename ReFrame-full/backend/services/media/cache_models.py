"""Pydantic models of the cache's own artifacts (ADR 0003: schemas are exported from these models).

* ``CacheManifest``: the validity record of one entry. Its presence and agreement with the files on disk
  is what makes an entry usable; the files alone prove nothing.
* ``PendingMarker``: written before generation starts and removed after it ends. A marker that outlives
  its writer means the generation was interrupted.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.services.media.cache_key import Stage

Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
NonNegInt = Annotated[int, Field(ge=0)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ArtifactRole(StrEnum):
    ORIGINAL = "original"
    PROBE_REPORT = "probe_report"
    AUDIO = "audio"
    PROXY = "proxy"
    METADATA = "metadata"
    SOURCE_MAP = "source_map"


class ArtifactRecord(_Strict):
    """One file belonging to an entry, as it looked when the entry was published."""

    role: ArtifactRole
    path: str  # relative to the video directory, POSIX separators
    size_bytes: NonNegInt
    sha256: Sha256
    mtime_ns: (
        NonNegInt  # a hint that lets "quick" verification skip hashing, never a proof
    )
    external: bool = False  # True: owned by another component (the original, the ingest-written report)

    @field_validator("path")
    @classmethod
    def _relative_and_clean(cls, value: str) -> str:
        parts = value.split("/")
        if (
            not value
            or value.startswith("/")
            or "\\" in value
            or "\x00" in value
            or ":" in parts[0]
            or any(p in ("", ".", "..") for p in parts)
        ):
            raise ValueError("path must be a clean relative POSIX path")
        return value


class SourceIdentity(_Strict):
    sha256: Sha256
    size_bytes: NonNegInt


class GenerationInfo(_Strict):
    started_at: datetime
    finished_at: datetime
    duration_s: Annotated[float, Field(ge=0)]


class CacheManifest(_Strict):
    """Validity record for one cache entry (the ``cache_manifest`` artifact)."""

    cache_version: Literal[1] = 1
    stage: Stage
    key_digest: Sha256
    key_components: dict[
        str, Any
    ]  # the canonical key, kept so a mismatch can be explained
    source: SourceIdentity
    owned_directory: str | None = (
        None  # directory this entry owns and may delete on invalidation
    )
    artifacts: list[ArtifactRecord]
    generation: GenerationInfo

    @model_validator(mode="after")
    def _consistent(self) -> CacheManifest:
        roles = [a.role for a in self.artifacts]
        if len(set(roles)) != len(roles):
            raise ValueError("duplicate artifact role")
        if self.key_components.get("source") != self.source.model_dump(mode="json"):
            raise ValueError("source does not match key_components")
        if self.key_components.get("stage") != self.stage.value:
            raise ValueError("stage does not match key_components")
        if self.owned_directory is not None:
            prefix = self.owned_directory.rstrip("/") + "/"
            for a in self.artifacts:
                if not a.external and not a.path.startswith(prefix):
                    raise ValueError("non-external artifact outside owned_directory")
        return self

    def record(self, role: ArtifactRole) -> ArtifactRecord | None:
        return next((a for a in self.artifacts if a.role is role), None)


class PendingMarker(_Strict):
    """Left behind only if the generating process died before it could remove it."""

    cache_version: Literal[1] = 1
    stage: Stage
    key_digest: Sha256
    started_at: datetime
    pid: NonNegInt
