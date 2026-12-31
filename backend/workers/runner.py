import sqlite3
import sys
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from backend.core.artifact_store import ArtifactStore, utc_now_iso
from backend.core.cache import cache_key
from backend.core.config import data_dir as default_data_dir
from backend.core.errors import (
    ApprovalRequired,
    ArtifactValidationError,
    EditorError,
    RevisionLimitExceeded,
    StageNotImplemented,
    StageTimeout,
    UpstreamMissing,
)
from backend.core.manifest import Manifest, StageDef
from backend.services.approvals import ApprovalService
from backend.services.projects import load_project_config

try:
    import resource
except ImportError:
    resource = None  # type: ignore[assignment]

StageImpl = Callable[["StageContext"], dict[str, BaseModel]]
CacheFacts = Callable[["StageContext"], dict[str, Any]]
OutputsIntact = Callable[["StageContext", Mapping[str, BaseModel]], bool]


@dataclass(frozen=True)
class StageHooks:
    """Optional parts of a registered stage (decision 0025)."""

    cache_facts: CacheFacts | None = None
    outputs_intact: OutputsIntact | None = None


_REGISTRY: dict[str, tuple[str, StageImpl]] = {}
_HOOKS: dict[str, StageHooks] = {}


def register_stage(
    stage_id: str,
    impl: StageImpl,
    impl_version: str = "1",
    *,
    cache_facts: CacheFacts | None = None,
    outputs_intact: OutputsIntact | None = None,
) -> None:
    """Register the code of a stage.

    Args:
        stage_id: ID of the stage in the manifest.
        impl: Runs the stage and returns one model for each declared output.
        impl_version: Part of the cache key. Change it when the code gives different results.
        cache_facts: Returns values for ``cache_key_fields`` that are not in the project config, such as
            tool versions. They replace config values with the same name, in the cache key only.
        outputs_intact: Checks files that the stage wrote outside the artifact store. If it returns
            ``False``, the cached result is not used and the stage runs again.
    """
    _REGISTRY[stage_id] = (str(impl_version), impl)
    _HOOKS[stage_id] = StageHooks(cache_facts, outputs_intact)


@dataclass
class StageContext:
    project_id: str
    stage: StageDef
    inputs: dict[str, BaseModel]
    config: dict[str, Any]
    started_monotonic: float = field(default_factory=time.monotonic)
    data_dir: Path = field(default_factory=default_data_dir)

    @property
    def stage_id(self) -> str:
        return self.stage.id

    def check_deadline(self) -> None:
        elapsed = time.monotonic() - self.started_monotonic
        if elapsed > self.stage.timeout_seconds:
            raise StageTimeout(
                f"stage '{self.stage.id}' exceeded its timeout of "
                f"{self.stage.timeout_seconds} seconds (ran {elapsed:.1f}s)"
            )


@dataclass
class StageRunResult:
    project_id: str
    stage_id: str
    status: str
    artifact_id: str | None = None
    artifact_ids: dict[str, str] = field(default_factory=dict)
    cache_hit: bool = False
    duration_ms: int | None = None
    error: str | None = None
    cache_key: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "stage_id": self.stage_id,
            "status": self.status,
            "artifact_id": self.artifact_id,
            "artifact_ids": dict(self.artifact_ids),
            "cache_hit": self.cache_hit,
            "duration_ms": self.duration_ms,
            "error": self.error,
            "cache_key": self.cache_key,
        }


def _peak_rss_mb() -> float | None:
    if resource is None:
        return None
    try:
        value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    except (ValueError, OSError):
        return None
    if sys.platform == "darwin":
        return value / (1024 * 1024)
    return value / 1024


class StageRunner:
    def __init__(
        self,
        conn: sqlite3.Connection,
        manifest: Manifest,
        data_dir: str | Path,
        config: dict[str, Any] | None = None,
        implementations: dict[str, Any] | None = None,
        store: ArtifactStore | None = None,
    ):
        self.conn = conn
        self.manifest = manifest
        self.data_dir = Path(data_dir)
        self.config = dict(config or {})
        self.implementations = dict(implementations or {})
        self.store = store or ArtifactStore(self.data_dir)
        self.approvals = ApprovalService(conn, manifest, self.store)

    def _impl_for(self, stage_id: str) -> tuple[str, StageImpl] | None:
        if stage_id in self.implementations:
            value = self.implementations[stage_id]
            if isinstance(value, tuple):
                return str(value[0]), value[1]
            return "1", value
        return _REGISTRY.get(stage_id)

    def _hooks_for(self, stage_id: str) -> StageHooks:
        if stage_id in self.implementations:  # hooks belong to the registered implementation
            return StageHooks()
        return _HOOKS.get(stage_id, StageHooks())

    def _merged_config(self, project_id: str) -> dict[str, Any]:
        merged = load_project_config(self.data_dir, project_id)
        merged.update(self.config)
        return merged

    def _finish_run(
        self,
        run_id: str,
        status: str,
        started_monotonic: float,
        error: str | None,
        cache_hit: bool = False,
        artifact_id: str | None = None,
        cache_key_value: str | None = None,
    ) -> int:
        duration_ms = round((time.monotonic() - started_monotonic) * 1000)
        self.conn.execute(
            "UPDATE stage_runs SET status = ?, finished_at = ?, error = ?, duration_ms = ?, "
            "cache_hit = ?, peak_rss_mb = ?, artifact_id = COALESCE(?, artifact_id), "
            "cache_key = COALESCE(?, cache_key) WHERE id = ?",
            (
                status,
                utc_now_iso(),
                error,
                duration_ms,
                1 if cache_hit else 0,
                _peak_rss_mb(),
                artifact_id,
                cache_key_value,
                run_id,
            ),
        )
        self.conn.commit()
        return duration_ms

    def run_stage(self, project_id: str, stage_id: str) -> StageRunResult:
        stage = self.manifest.get_stage(stage_id)
        found = self._impl_for(stage_id)
        if found is None:
            raise StageNotImplemented(f"stage '{stage_id}' has no implementation registered")
        impl_version, impl = found

        inputs: dict[str, BaseModel] = {}
        input_records = {}
        for artifact_type in stage.inputs:
            producer = self.manifest.producer_for(artifact_type)
            assert producer is not None
            record = self.store.latest(project_id, producer.id, artifact_type)
            if record is None:
                raise UpstreamMissing(
                    f"stage '{stage_id}' needs '{artifact_type}' from stage "
                    f"'{producer.id}', but no artifact exists yet"
                )
            inputs[artifact_type] = record.data
            input_records[artifact_type] = record

        for artifact_type, record in input_records.items():
            producer = self.manifest.producer_for(artifact_type)
            assert producer is not None
            if producer.requires_approval:
                self.approvals.require_approval(project_id, producer.id, record.content_sha256)

        config = self._merged_config(project_id)
        upstream_hashes = {t: rec.content_sha256 for t, rec in input_records.items()}
        hooks = self._hooks_for(stage_id)
        lookup = StageContext(project_id, stage, inputs, config, data_dir=self.data_dir)
        facts = hooks.cache_facts(lookup) if hooks.cache_facts else {}
        key = cache_key(
            stage.id, impl_version, upstream_hashes, {**config, **facts}, stage.cache_key_fields
        )

        cached = self._cached_result(project_id, stage, key, lookup, hooks)
        if cached is not None:
            return cached

        completed = self.conn.execute(
            "SELECT COUNT(*) FROM stage_runs WHERE project_id = ? AND stage_id = ? AND status = 'completed'",
            (project_id, stage_id),
        ).fetchone()[0]
        if completed > stage.max_revisions:
            raise RevisionLimitExceeded(
                f"stage '{stage_id}' has used its {stage.max_revisions} revision(s); "
                f"refusing another non-cached run"
            )

        run_id = "r_" + uuid.uuid4().hex[:12]
        started_at = utc_now_iso()
        self.conn.execute(
            "INSERT INTO stage_runs (id, project_id, stage_id, status, cache_key, started_at, cache_hit) "
            "VALUES (?, ?, ?, 'running', ?, ?, 0)",
            (run_id, project_id, stage_id, key, started_at),
        )
        self.conn.commit()

        ctx = StageContext(
            project_id=project_id,
            stage=stage,
            inputs=inputs,
            config=config,
            data_dir=self.data_dir,
        )
        try:
            outputs = impl(ctx)
        except Exception as exc:
            self._finish_run(run_id, "failed", ctx.started_monotonic, str(exc) or repr(exc))
            raise

        duration_ms = round((time.monotonic() - ctx.started_monotonic) * 1000)
        if duration_ms / 1000 > stage.timeout_seconds:
            message = (
                f"timeout: stage '{stage_id}' exceeded its timeout of "
                f"{stage.timeout_seconds} seconds"
            )
            self._finish_run(run_id, "failed", ctx.started_monotonic, message, cache_key_value=key)
            raise StageTimeout(message)

        if not isinstance(outputs, dict):
            message = f"stage '{stage_id}' must return a dict of artifact type to model"
            self._finish_run(run_id, "failed", ctx.started_monotonic, message, cache_key_value=key)
            raise ArtifactValidationError(message)
        missing = [t for t in stage.outputs if t not in outputs]
        extra = [t for t in outputs if t not in stage.outputs]
        if missing or extra:
            message = (
                f"stage '{stage_id}' outputs mismatch: missing {missing}, unexpected {extra}, "
                f"expected {stage.outputs}"
            )
            self._finish_run(run_id, "failed", ctx.started_monotonic, message, cache_key_value=key)
            raise ArtifactValidationError(message)
        try:
            payloads = {t: self.store.data_dict(t, outputs[t]) for t in stage.outputs}
        except ArtifactValidationError as exc:
            self._finish_run(run_id, "failed", ctx.started_monotonic, str(exc), cache_key_value=key)
            raise

        rss = _peak_rss_mb()
        upstream = [
            {
                "artifact_id": input_records[t].artifact_id,
                "content_sha256": input_records[t].content_sha256,
            }
            for t in stage.inputs
        ]
        metrics = {"duration_ms": duration_ms, "cache_hit": False, "peak_rss_mb": rss}
        records = {}
        try:
            for artifact_type in stage.outputs:
                records[artifact_type] = self.store.write(
                    project_id,
                    stage_id,
                    artifact_type,
                    payloads[artifact_type],
                    upstream=upstream,
                    metrics=metrics,
                )
        except Exception as exc:
            self._finish_run(run_id, "failed", ctx.started_monotonic, str(exc), cache_key_value=key)
            raise

        primary_id = records[stage.outputs[0]].artifact_id
        self._finish_run(
            run_id,
            "completed",
            ctx.started_monotonic,
            None,
            artifact_id=primary_id,
            cache_key_value=key,
        )
        return StageRunResult(
            project_id=project_id,
            stage_id=stage_id,
            status="completed",
            artifact_id=primary_id,
            artifact_ids={t: rec.artifact_id for t, rec in records.items()},
            cache_hit=False,
            duration_ms=duration_ms,
            cache_key=key,
        )

    def _cached_result(
        self, project_id: str, stage: StageDef, key: str, ctx: StageContext, hooks: StageHooks
    ) -> StageRunResult | None:
        row = self.conn.execute(
            "SELECT * FROM stage_runs WHERE project_id = ? AND stage_id = ? "
            "AND status IN ('completed', 'cached') AND cache_key = ? "
            "ORDER BY rowid DESC LIMIT 1",
            (project_id, stage.id, key),
        ).fetchone()
        if row is None:
            return None
        records = {}
        for artifact_type in stage.outputs:
            try:
                record = self.store.latest(project_id, stage.id, artifact_type)
            except (EditorError, OSError, ValueError):
                return None
            if record is None:
                return None
            records[artifact_type] = record
        # Later stages read the latest artifacts, so an older result with this key must not count as a hit.
        if records[stage.outputs[0]].artifact_id != row["artifact_id"]:
            return None
        outputs = {t: rec.data for t, rec in records.items()}
        if hooks.outputs_intact and not hooks.outputs_intact(ctx, outputs):
            return None
        run_id = "r_" + uuid.uuid4().hex[:12]
        self.conn.execute(
            "INSERT INTO stage_runs (id, project_id, stage_id, status, cache_key, artifact_id, "
            "started_at, finished_at, duration_ms, cache_hit, peak_rss_mb) "
            "VALUES (?, ?, ?, 'cached', ?, ?, ?, ?, 0, 1, ?)",
            (
                run_id,
                project_id,
                stage.id,
                key,
                records[stage.outputs[0]].artifact_id,
                utc_now_iso(),
                utc_now_iso(),
                _peak_rss_mb(),
            ),
        )
        self.conn.commit()
        return StageRunResult(
            project_id=project_id,
            stage_id=stage.id,
            status="cached",
            artifact_id=records[stage.outputs[0]].artifact_id,
            artifact_ids={t: rec.artifact_id for t, rec in records.items()},
            cache_hit=True,
            duration_ms=0,
            cache_key=key,
        )

    def recover(self, project_id: str) -> int:
        cursor = self.conn.execute(
            "UPDATE stage_runs SET status = 'interrupted', finished_at = ?, "
            "error = COALESCE(error, 'interrupted: stage was running when the runner recovered') "
            "WHERE project_id = ? AND status = 'running'",
            (utc_now_iso(), project_id),
        )
        self.conn.commit()
        artifacts_root = self.data_dir / project_id / "artifacts"
        if artifacts_root.exists():
            for tmp_path in artifacts_root.rglob("*.tmp"):
                tmp_path.unlink(missing_ok=True)
        return int(cursor.rowcount or 0)

    def run_pipeline(self, project_id: str) -> list[StageRunResult]:
        self.recover(project_id)
        results: list[StageRunResult] = []
        for stage in self.manifest.ordered_stages():
            try:
                results.append(self.run_stage(project_id, stage.id))
            except ApprovalRequired as exc:
                results.append(
                    StageRunResult(
                        project_id=project_id,
                        stage_id=stage.id,
                        status="awaiting_approval",
                        error=str(exc),
                    )
                )
                break
        return results
