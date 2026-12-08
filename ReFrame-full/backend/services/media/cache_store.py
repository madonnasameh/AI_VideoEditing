"""Cache storage: where manifests live and how artifact files are checked. No key logic here.

Layout inside a video directory (``<projects>/<project>/media/<video>/``)::

    cache/
        probe.manifest.json      validity record of the probe_report entry
        derive.manifest.json     validity record of the derived set in derived/
        <stage>.pending.json     present only while (or after an interrupted) generation
        locks/<stage>.lock       OS advisory lock files (never deleted)

Existing artifact locations are not moved: ``metadata.json`` (probe report) and ``derived/`` stay where
the ingest and derive components put them, and the manifests describe them from the side.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from pydantic import ValidationError

from backend.services.media.cache_config import CacheConfig
from backend.services.media.cache_key import CACHE_FORMAT_VERSION, Stage
from backend.services.media.cache_lock import FileLock
from backend.services.media.cache_models import (
    ArtifactRecord,
    CacheManifest,
    PendingMarker,
)
from backend.services.media.errors import StorageError
from backend.services.media.safety import safe_join
from backend.services.media.store import MediaStore, atomic_write_json
from backend.services.media.verify import sha256_file

CACHE_DIR = "cache"
LOCK_DIR = "locks"
DERIVED_DIR_NAME = "derived"


class CacheStatus(StrEnum):
    """State of a cache entry as seen by a lookup."""

    VALID = "valid"  # complete, matches the requested key, files verified
    MISSING = "missing"  # nothing recorded for this stage
    STALE = (
        "stale"  # recorded for a different key or cache format: the inputs have changed
    )
    INCOMPLETE = "incomplete"  # interrupted generation, or a recorded file is gone
    CORRUPT = "corrupt"  # unreadable manifest, or a file differs from what was recorded
    IN_PROGRESS = "in_progress"  # another worker is generating it right now


@dataclass(frozen=True)
class ManifestRead:
    manifest: CacheManifest | None
    status: CacheStatus | None  # None means the manifest was read successfully
    reason: str | None = None


class CacheStore:
    """Filesystem side of the cache for one :class:`MediaStore`."""

    def __init__(self, store: MediaStore, config: CacheConfig | None = None) -> None:
        self.store = store
        self.config = config or CacheConfig()

    # ---- paths ----------------------------------------------------------------------------------------
    def video_dir(self, project_id: str, video_id: str) -> Path:
        return self.store.video_dir(project_id, video_id)

    def cache_dir(self, project_id: str, video_id: str) -> Path:
        return safe_join(self.video_dir(project_id, video_id), CACHE_DIR)

    def manifest_path(self, project_id: str, video_id: str, stage: Stage) -> Path:
        return self.cache_dir(project_id, video_id) / f"{stage.value}.manifest.json"

    def pending_path(self, project_id: str, video_id: str, stage: Stage) -> Path:
        return self.cache_dir(project_id, video_id) / f"{stage.value}.pending.json"

    def _ensure_cache_dir(self, project_id: str, video_id: str) -> Path:
        path = self.cache_dir(project_id, video_id)
        try:
            path.mkdir(mode=0o700, exist_ok=True)
        except OSError as exc:
            raise StorageError(detail=f"cannot create cache directory: {exc}") from exc
        return path

    # ---- locking --------------------------------------------------------------------------------------
    def lock(self, project_id: str, video_id: str, stage: Stage) -> FileLock:
        directory = self._ensure_cache_dir(project_id, video_id) / LOCK_DIR
        return FileLock(
            directory / f"{stage.value}.lock",
            timeout_s=self.config.lock_timeout_s,
            poll_interval_s=self.config.lock_poll_interval_s,
        )

    # ---- manifests ------------------------------------------------------------------------------------
    def read_manifest(
        self, project_id: str, video_id: str, stage: Stage
    ) -> ManifestRead:
        """Read and validate a manifest without raising for bad content: the result carries the status."""
        path = self.manifest_path(project_id, video_id, stage)
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return ManifestRead(None, CacheStatus.MISSING, "no manifest")
        except (OSError, UnicodeDecodeError) as exc:
            return ManifestRead(
                None, CacheStatus.CORRUPT, f"manifest unreadable: {exc}"
            )
        try:
            raw = json.loads(text)
        except ValueError as exc:
            return ManifestRead(
                None, CacheStatus.CORRUPT, f"manifest is not valid JSON: {exc}"
            )
        if not isinstance(raw, dict):
            return ManifestRead(
                None, CacheStatus.CORRUPT, "manifest is not a JSON object"
            )
        version = raw.get("cache_version")
        if version != CACHE_FORMAT_VERSION:
            return ManifestRead(
                None,
                CacheStatus.STALE,
                f"cache format version {version!r} != {CACHE_FORMAT_VERSION}",
            )
        try:
            manifest = CacheManifest.model_validate(raw)
        except ValidationError as exc:
            return ManifestRead(
                None,
                CacheStatus.CORRUPT,
                f"manifest failed validation: {exc.error_count()} error(s)",
            )
        if manifest.stage is not stage:
            return ManifestRead(
                None,
                CacheStatus.CORRUPT,
                f"manifest is for stage {manifest.stage.value}",
            )
        return ManifestRead(manifest, None)

    def write_manifest(
        self, project_id: str, video_id: str, manifest: CacheManifest
    ) -> None:
        """Atomically publish a manifest. This is the last step of generating an entry."""
        self._ensure_cache_dir(project_id, video_id)
        atomic_write_json(
            self.manifest_path(project_id, video_id, manifest.stage), manifest
        )

    def delete_manifest(self, project_id: str, video_id: str, stage: Stage) -> bool:
        try:
            self.manifest_path(project_id, video_id, stage).unlink()
        except FileNotFoundError:
            return False
        return True

    # ---- pending marker -------------------------------------------------------------------------------
    def mark_pending(
        self, project_id: str, video_id: str, stage: Stage, key_digest: str
    ) -> None:
        self._ensure_cache_dir(project_id, video_id)
        marker = PendingMarker(
            stage=stage,
            key_digest=key_digest,
            started_at=datetime.now(UTC),
            pid=os.getpid(),
        )
        atomic_write_json(self.pending_path(project_id, video_id, stage), marker)

    def clear_pending(self, project_id: str, video_id: str, stage: Stage) -> None:
        with contextlib.suppress(FileNotFoundError):
            self.pending_path(project_id, video_id, stage).unlink()

    def read_pending(
        self, project_id: str, video_id: str, stage: Stage
    ) -> PendingMarker | None:
        """The marker, or ``None`` if absent. An unreadable marker still means "interrupted": it is
        reported as a marker with a placeholder digest rather than ignored."""
        path = self.pending_path(project_id, video_id, stage)
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except (OSError, UnicodeDecodeError):
            return PendingMarker(
                stage=stage,
                key_digest="0" * 64,
                started_at=datetime.fromtimestamp(0, UTC),
                pid=0,
            )
        try:
            return PendingMarker.model_validate_json(text)
        except ValueError:
            return PendingMarker(
                stage=stage,
                key_digest="0" * 64,
                started_at=datetime.fromtimestamp(0, UTC),
                pid=0,
            )

    # ---- file verification ---------------------------------------------------------------------------
    def check_files(
        self,
        project_id: str,
        video_id: str,
        records: list[ArtifactRecord],
        *,
        mode: str,
    ) -> tuple[CacheStatus | None, list[str]]:
        """Verify recorded files. Returns ``(None, [])`` if all are intact, else the worst status and reasons.

        A file that is gone is ``INCOMPLETE``; a file that exists but differs (type, size, content) is
        ``CORRUPT``. In ``quick`` mode the SHA-256 is recomputed only when the modification time moved.
        """
        base = self.video_dir(project_id, video_id)
        missing: list[str] = []
        corrupt: list[str] = []
        for rec in records:
            path = base.joinpath(*rec.path.split("/"))
            try:
                info = path.lstat()
            except FileNotFoundError:
                missing.append(f"{rec.path} is missing")
                continue
            except OSError as exc:
                corrupt.append(f"{rec.path} cannot be inspected: {exc}")
                continue
            if path.is_symlink() or not path.is_file():
                corrupt.append(f"{rec.path} is not a regular file")
            elif info.st_size != rec.size_bytes:
                corrupt.append(
                    f"{rec.path} has size {info.st_size}, recorded {rec.size_bytes}"
                )
            elif mode == "full" or info.st_mtime_ns != rec.mtime_ns:
                try:
                    actual = sha256_file(path)
                except OSError as exc:
                    corrupt.append(f"{rec.path} cannot be read: {exc}")
                    continue
                if actual != rec.sha256:
                    corrupt.append(
                        f"{rec.path} content differs from the recorded SHA-256"
                    )
        if corrupt:
            return CacheStatus.CORRUPT, corrupt + missing
        if missing:
            return CacheStatus.INCOMPLETE, missing
        return None, []

    def describe_file(
        self,
        project_id: str,
        video_id: str,
        role,
        rel_path: str,
        *,
        sha256: str | None = None,
        external: bool = False,
    ) -> ArtifactRecord:  # type: ignore[no-untyped-def]
        """Build the record for a file as it is now. Pass ``sha256`` when it was already verified."""
        path = self.video_dir(project_id, video_id).joinpath(*rel_path.split("/"))
        info = path.lstat()
        return ArtifactRecord(
            role=role,
            path=rel_path,
            size_bytes=info.st_size,
            sha256=sha256 or sha256_file(path),
            mtime_ns=info.st_mtime_ns,
            external=external,
        )

    # ---- removal --------------------------------------------------------------------------------------
    def abandoned_directories(self, project_id: str, video_id: str) -> list[Path]:
        """``derived.tmp-*`` and ``derived.old-*`` siblings: leftovers of an interrupted derive."""
        media = self.video_dir(project_id, video_id)
        try:
            return sorted(
                p
                for pattern in (
                    f"{DERIVED_DIR_NAME}.tmp-*",
                    f"{DERIVED_DIR_NAME}.old-*",
                )
                for p in media.glob(pattern)
                if p.is_dir() and not p.is_symlink()
            )
        except OSError:
            return []

    def sweep_abandoned(self, project_id: str, video_id: str) -> int:
        """Delete abandoned staging/backup directories. The caller must hold the derive lock: with it held
        no cache-managed derive can be running, so nothing live is removed."""
        removed = 0
        for path in self.abandoned_directories(project_id, video_id):
            shutil.rmtree(path, ignore_errors=True)
            removed += 0 if path.exists() else 1
        return removed

    def remove_owned_directory(
        self, project_id: str, video_id: str, relative: str
    ) -> bool:
        """Delete a directory an entry owns, in two steps so no reader ever sees half of it: rename it
        away (atomic), then remove the renamed directory. Refuses anything outside the video directory and
        symlinks. Returns whether something was removed."""
        base = self.video_dir(project_id, video_id)
        parts = relative.split("/")
        if any(p in ("", ".", "..") for p in parts) or "\\" in relative:
            raise StorageError(detail="refusing to remove an unclean path")
        unresolved = base.joinpath(*parts)
        if (
            unresolved.is_symlink()
        ):  # checked before resolving: safe_join would follow the link
            raise StorageError(detail="refusing to remove a symlink")
        target = safe_join(base, *parts)
        if target == base.resolve():
            raise StorageError(detail="refusing to remove the video directory")
        if not target.exists():
            return False
        graveyard = target.with_name(f"{target.name}.old-{uuid.uuid4().hex}")
        try:
            os.rename(target, graveyard)
        except OSError as exc:
            raise StorageError(detail=f"cannot remove {relative}: {exc}") from exc
        shutil.rmtree(graveyard, ignore_errors=True)
        return True
