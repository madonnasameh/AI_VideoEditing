"""Cached access to Phase 2 artifacts: the single entry point downstream stages should use.

    service = CachedMediaService(store, ingest_cfg)
    probe   = service.probe_report(project_id, video_id)    # -> CachedProbe   (.report)
    derived = service.derived(project_id, video_id)         # -> CachedDerived  (.audio_path, .proxy_path,
                                                            #                    .metadata, .source_map)

Both calls return a verified entry, generating or regenerating it only if needed. All methods are blocking
(they may run FFmpeg); from async code use ``asyncio.to_thread``.

Request flow for ``derived``:

1. resolve the probe report (itself cached); compute the derive key from source, configuration, tool
   versions and the report;
2. lookup without a lock. ``VALID`` -> return (a *hit*, no lock taken, no subprocess run);
3. otherwise take the entry's exclusive lock, look up again (another worker may have finished while we
   waited), and only then generate;
4. generation: sweep abandoned staging directories, write the pending marker, run ``derive_media`` with
   ``replace=True`` (its own staging + atomic swap), build the manifest from the verified results, publish
   it atomically, remove the pending marker.

The manifest is published last, so every state a crash can leave behind reads as ``INCOMPLETE``/``MISSING``/
``CORRUPT`` and is regenerated, never reused. See docs/media-cache.md.
"""

from __future__ import annotations

import functools
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from backend.services.media.cache_config import CacheConfig
from backend.services.media.cache_key import (
    CacheKey,
    Stage,
    derive_key,
    diff_components,
    probe_key,
)
from backend.services.media.cache_models import (
    ArtifactRole,
    CacheManifest,
    GenerationInfo,
    SourceIdentity,
)
from backend.services.media.cache_store import DERIVED_DIR_NAME, CacheStatus, CacheStore
from backend.services.media.config import DeriveConfig, IngestConfig
from backend.services.media.derive import (
    AUDIO_FILE,
    PROXY_FILE,
    DerivedMediaResult,
    derive_media,
)
from backend.services.media.derive_models import MediaMetadata, SourceMap
from backend.services.media.errors import (
    ArtifactInvalid,
    InvalidIdentifier,
    SourceModified,
    StorageError,
    ToolNotFound,
)
from backend.services.media.inspector import probe_media
from backend.services.media.models import ProbeReport, VideoRecord
from backend.services.media.proc import resolve_tool, run_tool
from backend.services.media.store import (
    DERIVED_METADATA_FILE,
    METADATA_FILE,
    SOURCE_MAP_FILE,
    MediaStore,
)
from backend.services.media.verify import sha256_file

log = logging.getLogger(__name__)

VerifyMode = Literal["quick", "full"]


# ---- results ---------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class CacheLookup:
    """Outcome of a read-only lookup. ``valid`` is the only state in which an entry may be consumed."""

    stage: Stage
    status: CacheStatus
    key_digest: str
    reasons: tuple[str, ...] = ()
    manifest: CacheManifest | None = None

    @property
    def valid(self) -> bool:
        return self.status is CacheStatus.VALID


@dataclass(frozen=True)
class CachedProbe:
    report: ProbeReport
    manifest: CacheManifest
    hit: bool  # True: served from an existing entry; False: this call (re)generated it

    @property
    def key_digest(self) -> str:
        return self.manifest.key_digest


@dataclass(frozen=True)
class CachedDerived:
    directory: Path
    audio_path: Path
    proxy_path: Path
    metadata: MediaMetadata
    source_map: SourceMap
    manifest: CacheManifest
    hit: bool

    @property
    def key_digest(self) -> str:
        return self.manifest.key_digest


# ---- tool versions ---------------------------------------------------------------------------------------
@functools.lru_cache(maxsize=32)
def _version_of(path: str, mtime_ns: int) -> str | None:
    try:
        result = run_tool([path, "-version"], timeout_s=30)
    except Exception:  # noqa: BLE001 - an unreadable version is recorded as unknown, never fatal here
        return None
    lines = result.stdout.decode("utf-8", "replace").splitlines()
    parts = lines[0].split() if lines else []
    if (
        len(parts) >= 3
        and parts[1] == "version"
        and len(parts[2]) <= 64
        and parts[2].isprintable()
    ):
        return parts[2]
    return None


def tool_version(name_or_path: str) -> str | None:
    """Version string of an FFmpeg-family tool (``6.1.1-3ubuntu5``), or ``None`` if it cannot be read.
    Re-read when the binary's modification time changes, so an in-place upgrade is noticed."""
    try:
        path = resolve_tool(name_or_path)
        return _version_of(path, os.stat(path).st_mtime_ns)
    except (ToolNotFound, OSError):
        return None


# ---- service ---------------------------------------------------------------------------------------------
class CachedMediaService:
    """Lookup, reuse, regeneration and invalidation of the Phase 2 artifacts of stored videos."""

    def __init__(
        self,
        store: MediaStore,
        ingest_cfg: IngestConfig,
        derive_cfg: DeriveConfig | None = None,
        cache_cfg: CacheConfig | None = None,
        *,
        probe_fn: Callable[..., ProbeReport] = probe_media,
        derive_fn: Callable[..., DerivedMediaResult] = derive_media,
        tool_version_fn: Callable[[str], str | None] = tool_version,
    ) -> None:
        self.store = store
        self.ingest_cfg = ingest_cfg
        self.derive_cfg = derive_cfg or DeriveConfig()
        self.cache_cfg = cache_cfg or CacheConfig()
        self.cache = CacheStore(store, self.cache_cfg)
        self._probe_fn = probe_fn
        self._derive_fn = derive_fn
        self._tool_version = tool_version_fn

    # ==================================================================================================
    # keys
    # ==================================================================================================
    def probe_cache_key(self, record: VideoRecord) -> CacheKey:
        return probe_key(
            source_sha256=record.sha256,
            source_size_bytes=record.size_bytes,
            ingest_cfg=self.ingest_cfg,
            ffprobe_version=self._tool_version(self.ingest_cfg.ffprobe_path),
        )

    def derive_cache_key(
        self, record: VideoRecord, report: ProbeReport, probe_key_digest: str
    ) -> CacheKey:
        return derive_key(
            source_sha256=record.sha256,
            source_size_bytes=record.size_bytes,
            ingest_cfg=self.ingest_cfg,
            derive_cfg=self.derive_cfg,
            report=report,
            probe_key_digest=probe_key_digest,
            ffmpeg_version=self._tool_version(self.ingest_cfg.ffmpeg_path),
            ffprobe_version=self._tool_version(self.ingest_cfg.ffprobe_path),
        )

    # ==================================================================================================
    # original media
    # ==================================================================================================
    def original_path(self, record: VideoRecord) -> Path:
        return self.store.original_path(
            record.project_id, record.video_id, record.original_file
        )

    def verify_original(
        self, project_id: str, video_id: str, *, deep: bool = True
    ) -> VideoRecord:
        """Check the immutable original against its record by re-hashing the whole file.

        ``deep=False`` compares only the file size. It is cheap but misses any change that keeps the size,
        so never rely on it before rendering.

        Raises :class:`SourceModified`. A changed original is never "stale": it is corruption or tampering
        and must not silently lead to derived media for different content under the same video id."""
        record = self.store.read_record(project_id, video_id)
        self._check_original(record, None, "full" if deep else "quick", force_hash=deep)
        return record

    def _check_original(
        self,
        record: VideoRecord,
        hint,
        mode: VerifyMode,
        *,
        force_hash: bool = False,  # type: ignore[no-untyped-def]
    ) -> None:
        try:
            path = self.original_path(record)
        except (
            InvalidIdentifier
        ) as exc:  # safe_join refuses a path that resolves outside the video directory
            raise SourceModified(
                detail="original resolves outside its directory (symlink?)"
            ) from exc
        try:
            info = path.lstat()
        except FileNotFoundError as exc:
            raise SourceModified(detail="original is missing") from exc
        except OSError as exc:
            raise StorageError(detail=f"cannot inspect original: {exc}") from exc
        if path.is_symlink() or not path.is_file():
            raise SourceModified(detail="original is not a regular file")
        if info.st_size != record.size_bytes:
            raise SourceModified(
                detail=f"original is {info.st_size} bytes, recorded {record.size_bytes}"
            )
        # The original is write-once and read-only, so an unchanged mtime is trusted as a hint. Only when it
        # moved (or a deep check is requested) is the whole file re-hashed.
        moved = hint is not None and hint.mtime_ns != info.st_mtime_ns
        if force_hash or moved:
            if sha256_file(path) != record.sha256:
                raise SourceModified(
                    detail="original no longer matches its recorded SHA-256"
                )

    # ==================================================================================================
    # lookups (read-only)
    # ==================================================================================================
    def lookup(
        self,
        project_id: str,
        video_id: str,
        stage: Stage,
        *,
        verify: VerifyMode | None = None,
    ) -> CacheLookup:
        """Report the state of an entry without generating, locking or modifying anything."""
        record = self.store.read_record(project_id, video_id)
        mode = verify or self.cache_cfg.verify
        if stage is Stage.PROBE:
            return self._lookup_probe(
                record, self.probe_cache_key(record), mode, holding_lock=False
            )[0]
        report = self.store.read_metadata(project_id, video_id)
        pkey = self.probe_cache_key(record)
        upstream = self._lookup_probe(record, pkey, mode, holding_lock=False)[0]
        key = self.derive_cache_key(record, report, pkey.digest)
        if not upstream.valid:
            return CacheLookup(
                Stage.DERIVE,
                CacheStatus.STALE,
                key.digest,
                (f"upstream probe_report is {upstream.status.value}",),
            )
        return self._lookup_derive(record, key, mode, holding_lock=False)[0]

    def _pending_status(
        self, record: VideoRecord, stage: Stage, key: CacheKey, holding_lock: bool
    ) -> CacheLookup | None:
        marker = self.cache.read_pending(record.project_id, record.video_id, stage)
        if marker is None:
            return None
        if not holding_lock:
            probe_lock = self.cache.lock(record.project_id, record.video_id, stage)
            if not probe_lock.try_acquire():
                return CacheLookup(
                    stage,
                    CacheStatus.IN_PROGRESS,
                    key.digest,
                    ("another worker is generating this entry",),
                )
            probe_lock.release()
        return CacheLookup(
            stage,
            CacheStatus.INCOMPLETE,
            key.digest,
            (
                f"generation started {marker.started_at.isoformat()} (pid {marker.pid}) never finished",
            ),
        )

    def _common_checks(
        self,
        record: VideoRecord,
        stage: Stage,
        key: CacheKey,
        mode: VerifyMode,
        holding_lock: bool,
    ) -> tuple[CacheLookup | None, CacheManifest | None]:
        """Shared lookup steps. Returns ``(early_result, manifest)``; ``early_result`` is set when the
        lookup is already decided."""
        p, v = record.project_id, record.video_id
        read = self.cache.read_manifest(p, v, stage)
        hint = read.manifest.record(ArtifactRole.ORIGINAL) if read.manifest else None
        self._check_original(record, hint, mode)  # may raise SourceModified
        pending = self._pending_status(record, stage, key, holding_lock)
        if pending is not None:
            return pending, None
        if read.manifest is None:
            reason = read.reason or "no manifest"
            if (
                stage is Stage.DERIVE
                and read.status is CacheStatus.MISSING
                and (self.cache.video_dir(p, v) / DERIVED_DIR_NAME).exists()
            ):
                reason = "derived/ exists but has no manifest (unrecorded provenance)"
            return CacheLookup(
                stage, read.status or CacheStatus.CORRUPT, key.digest, (reason,)
            ), None
        manifest = read.manifest
        if manifest.key_digest != key.digest:
            reasons = tuple(
                diff_components(manifest.key_components, key.components())
            ) or ("key digest differs",)
            return CacheLookup(
                stage, CacheStatus.STALE, key.digest, reasons, manifest
            ), None
        records = [a for a in manifest.artifacts if a.role is not ArtifactRole.ORIGINAL]
        status, reasons_list = self.cache.check_files(p, v, records, mode=mode)
        if status is not None:
            return CacheLookup(
                stage, status, key.digest, tuple(reasons_list), manifest
            ), None
        return None, manifest

    def _lookup_probe(
        self,
        record: VideoRecord,
        key: CacheKey,
        mode: VerifyMode,
        *,
        holding_lock: bool,
    ) -> tuple[CacheLookup, ProbeReport | None]:
        early, manifest = self._common_checks(
            record, Stage.PROBE, key, mode, holding_lock
        )
        if early is not None or manifest is None:
            return early or CacheLookup(
                Stage.PROBE, CacheStatus.CORRUPT, key.digest
            ), None
        path = self.cache.video_dir(record.project_id, record.video_id) / METADATA_FILE
        try:
            report = ProbeReport.model_validate_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return self._corrupt(
                Stage.PROBE,
                key,
                manifest,
                f"metadata.json does not validate: {_brief(exc)}",
            ), None
        if report.sha256 != key.source_sha256 or report.source_id != record.video_id:
            return self._corrupt(
                Stage.PROBE, key, manifest, "probe report belongs to a different source"
            ), None
        return CacheLookup(
            Stage.PROBE, CacheStatus.VALID, key.digest, (), manifest
        ), report

    def _lookup_derive(
        self,
        record: VideoRecord,
        key: CacheKey,
        mode: VerifyMode,
        *,
        holding_lock: bool,
    ) -> tuple[CacheLookup, tuple[MediaMetadata, SourceMap] | None]:
        early, manifest = self._common_checks(
            record, Stage.DERIVE, key, mode, holding_lock
        )
        if early is not None or manifest is None:
            return early or CacheLookup(
                Stage.DERIVE, CacheStatus.CORRUPT, key.digest
            ), None
        directory = (
            self.cache.video_dir(record.project_id, record.video_id) / DERIVED_DIR_NAME
        )
        expected = {
            a.path.split("/", 1)[1] for a in manifest.artifacts if not a.external
        }
        try:
            present = {entry.name for entry in directory.iterdir()}
        except OSError as exc:
            return self._corrupt(
                Stage.DERIVE, key, manifest, f"derived/ cannot be listed: {exc}"
            ), None
        if present != expected:
            return self._corrupt(
                Stage.DERIVE,
                key,
                manifest,
                f"derived/ holds unexpected entries: {sorted(present ^ expected)}",
            ), None
        try:
            metadata = MediaMetadata.model_validate_json(
                (directory / DERIVED_METADATA_FILE).read_text("utf-8")
            )
            source_map = SourceMap.model_validate_json(
                (directory / SOURCE_MAP_FILE).read_text("utf-8")
            )
        except (OSError, ValueError) as exc:
            return self._corrupt(
                Stage.DERIVE,
                key,
                manifest,
                f"derived JSON does not validate: {_brief(exc)}",
            ), None
        problems = _derive_consistency(record, manifest, metadata, source_map)
        if problems:
            return CacheLookup(
                Stage.DERIVE, CacheStatus.CORRUPT, key.digest, tuple(problems), manifest
            ), None
        return CacheLookup(Stage.DERIVE, CacheStatus.VALID, key.digest, (), manifest), (
            metadata,
            source_map,
        )

    @staticmethod
    def _corrupt(
        stage: Stage, key: CacheKey, manifest: CacheManifest, reason: str
    ) -> CacheLookup:
        return CacheLookup(stage, CacheStatus.CORRUPT, key.digest, (reason,), manifest)

    # ==================================================================================================
    # probe report
    # ==================================================================================================
    def probe_report(
        self,
        project_id: str,
        video_id: str,
        *,
        regenerate: bool = False,
        verify: VerifyMode | None = None,
    ) -> CachedProbe:
        """The validated ``ProbeReport`` of a stored video, re-probing only if the cache entry is not valid.

        A re-probe atomically replaces ``metadata.json``; the previous report is not kept. If probing now
        fails (for example because limits were tightened) the exception propagates and the existing
        ``metadata.json`` is left as it was."""
        record = self.store.read_record(project_id, video_id)
        mode = verify or self.cache_cfg.verify
        key = self.probe_cache_key(record)
        if not regenerate:
            lookup, report = self._lookup_probe(record, key, mode, holding_lock=False)
            if lookup.valid and report is not None and lookup.manifest is not None:
                log.debug("probe cache hit %s/%s", project_id, video_id)
                return CachedProbe(report, lookup.manifest, hit=True)
        with self.cache.lock(project_id, video_id, Stage.PROBE):
            if not regenerate:
                lookup, report = self._lookup_probe(
                    record, key, mode, holding_lock=True
                )
                if lookup.valid and report is not None and lookup.manifest is not None:
                    return CachedProbe(report, lookup.manifest, hit=True)
                log.info(
                    "probe cache %s for %s/%s: %s",
                    lookup.status.value,
                    project_id,
                    video_id,
                    "; ".join(lookup.reasons),
                )
            return self._generate_probe(record, key)

    def _generate_probe(self, record: VideoRecord, key: CacheKey) -> CachedProbe:
        p, v = record.project_id, record.video_id
        self._check_original(
            record, None, "full", force_hash=True
        )  # the report will claim this identity
        started = datetime.now(UTC)
        t0 = time.monotonic()
        self.cache.mark_pending(p, v, Stage.PROBE, key.digest)
        try:
            report = self._probe_fn(
                self.original_path(record),
                extension=Path(record.original_file).suffix.lower(),
                source_id=record.video_id,
                display_name=record.display_name,
                sha256=record.sha256,
                size_bytes=record.size_bytes,
                cfg=self.ingest_cfg,
            )
            self.store.write_metadata(
                p, v, report
            )  # atomic replace; old report stays if this raises
            manifest = self._probe_manifest(record, key, started, time.monotonic() - t0)
            self.cache.write_manifest(p, v, manifest)
        finally:
            self.cache.clear_pending(p, v, Stage.PROBE)
        return CachedProbe(report, manifest, hit=False)

    def adopt_probe_report(self, project_id: str, video_id: str) -> CachedProbe:
        """Record the *current* ``metadata.json`` as a valid entry without re-probing.

        Trust assertion by the caller: call it only where the report was just produced with this service's
        ``ingest_cfg`` (the end of ingest). It validates the report against the record, but cannot know which
        configuration produced it. Without this call the first ``probe_report`` simply probes once more."""
        record = self.store.read_record(project_id, video_id)
        key = self.probe_cache_key(record)
        with self.cache.lock(project_id, video_id, Stage.PROBE):
            report = self.store.read_metadata(project_id, video_id)
            if report.sha256 != record.sha256 or report.source_id != record.video_id:
                raise ArtifactInvalid(detail="probe report and video record disagree")
            self._check_original(record, None, "quick")
            now = datetime.now(UTC)
            manifest = self._probe_manifest(record, key, now, 0.0)
            self.cache.write_manifest(project_id, video_id, manifest)
        return CachedProbe(report, manifest, hit=False)

    def _probe_manifest(
        self, record: VideoRecord, key: CacheKey, started: datetime, took_s: float
    ) -> CacheManifest:
        p, v = record.project_id, record.video_id
        return CacheManifest(
            stage=Stage.PROBE,
            key_digest=key.digest,
            key_components=key.components(),
            source=SourceIdentity(sha256=record.sha256, size_bytes=record.size_bytes),
            owned_directory=None,
            artifacts=[
                self._original_record(record),
                self.cache.describe_file(
                    p, v, ArtifactRole.PROBE_REPORT, METADATA_FILE, external=True
                ),
            ],
            generation=GenerationInfo(
                started_at=started,
                finished_at=datetime.now(UTC),
                duration_s=round(took_s, 3),
            ),
        )

    def _original_record(self, record: VideoRecord):  # type: ignore[no-untyped-def]
        rel = f"original/{record.original_file}"
        # The hash is the one recorded at ingest and re-checked on the generation path.
        return self.cache.describe_file(
            record.project_id,
            record.video_id,
            ArtifactRole.ORIGINAL,
            rel,
            sha256=record.sha256,
            external=True,
        )

    # ==================================================================================================
    # derived media
    # ==================================================================================================
    def derived(
        self,
        project_id: str,
        video_id: str,
        *,
        regenerate: bool = False,
        verify: VerifyMode | None = None,
    ) -> CachedDerived:
        """The derived set (audio.wav, proxy.mp4, metadata.json, source_map.json), generated only if no valid
        entry exists for the current source, configuration, tool versions and probe report.

        ``regenerate=True`` forces a rebuild even if the entry is valid. Concurrent callers for the same video
        are serialised: one generates, the others wait and then reuse its result."""
        probe = self.probe_report(
            project_id, video_id, verify=verify
        )  # lock order: probe, then derive
        record = self.store.read_record(project_id, video_id)
        mode = verify or self.cache_cfg.verify
        key = self.derive_cache_key(record, probe.report, probe.key_digest)
        if not regenerate:
            lookup, payload = self._lookup_derive(record, key, mode, holding_lock=False)
            if lookup.valid and payload is not None and lookup.manifest is not None:
                log.debug("derive cache hit %s/%s", project_id, video_id)
                return self._cached_derived(record, lookup.manifest, payload, hit=True)
        with self.cache.lock(project_id, video_id, Stage.DERIVE):
            if not regenerate:
                lookup, payload = self._lookup_derive(
                    record, key, mode, holding_lock=True
                )
                if lookup.valid and payload is not None and lookup.manifest is not None:
                    return self._cached_derived(
                        record, lookup.manifest, payload, hit=True
                    )
                log.info(
                    "derive cache %s for %s/%s: %s",
                    lookup.status.value,
                    project_id,
                    video_id,
                    "; ".join(lookup.reasons),
                )
            return self._generate_derived(record, probe.report, key)

    def _cached_derived(
        self,
        record: VideoRecord,
        manifest: CacheManifest,
        payload: tuple[MediaMetadata, SourceMap],
        *,
        hit: bool,
    ) -> CachedDerived:
        directory = (
            self.cache.video_dir(record.project_id, record.video_id) / DERIVED_DIR_NAME
        )
        return CachedDerived(
            directory=directory,
            audio_path=directory / AUDIO_FILE,
            proxy_path=directory / PROXY_FILE,
            metadata=payload[0],
            source_map=payload[1],
            manifest=manifest,
            hit=hit,
        )

    def _generate_derived(
        self, record: VideoRecord, report: ProbeReport, key: CacheKey
    ) -> CachedDerived:
        p, v = record.project_id, record.video_id
        if self.cache_cfg.sweep_abandoned:
            swept = self.cache.sweep_abandoned(p, v)  # safe: we hold the derive lock
            if swept:
                log.warning(
                    "removed %d abandoned derive directories for %s/%s", swept, p, v
                )
        started = datetime.now(UTC)
        t0 = time.monotonic()
        self.cache.mark_pending(p, v, Stage.DERIVE, key.digest)
        try:
            result = self._derive_fn(
                self.original_path(record),
                report,
                self.store.derived_dir(p, v),
                ingest_cfg=self.ingest_cfg,
                derive_cfg=self.derive_cfg,
                replace=True,  # atomic swap; the previous set is restored if installing the new one fails
            )
            manifest = self._derive_manifest(
                record, key, result, started, time.monotonic() - t0
            )
            self.cache.write_manifest(p, v, manifest)
        except BaseException:
            # A failure can land anywhere, including after derive_media swapped the new files in but before
            # we recorded them (an interrupt inside that window cannot be excluded). If the previous manifest
            # no longer describes what is on disk, withdraw it. If the previous set was restored intact it
            # still matches, and stays valid for the configuration that built it.
            self._withdraw_manifest_if_inconsistent(p, v)
            raise
        finally:
            self.cache.clear_pending(p, v, Stage.DERIVE)
        payload = (result.metadata, result.source_map)
        return self._cached_derived(record, manifest, payload, hit=False)

    def _withdraw_manifest_if_inconsistent(
        self, project_id: str, video_id: str
    ) -> None:
        try:
            read = self.cache.read_manifest(project_id, video_id, Stage.DERIVE)
            if read.manifest is None:
                return
            records = [
                a
                for a in read.manifest.artifacts
                if a.role is not ArtifactRole.ORIGINAL
            ]
            status, _ = self.cache.check_files(
                project_id, video_id, records, mode="quick"
            )
            if status is not None:
                self.cache.delete_manifest(project_id, video_id, Stage.DERIVE)
        except Exception:
            log.exception(
                "could not reconcile the derive manifest for %s/%s",
                project_id,
                video_id,
            )

    def _derive_manifest(
        self,
        record: VideoRecord,
        key: CacheKey,
        result: DerivedMediaResult,
        started: datetime,
        took_s: float,
    ) -> CacheManifest:
        p, v = record.project_id, record.video_id
        md = result.metadata
        rel = f"{DERIVED_DIR_NAME}/"
        records = [
            self._original_record(record),
            # Audio and proxy hashes were verified by derive_media just before publishing; reuse them rather
            # than re-reading a multi-gigabyte proxy.
            self.cache.describe_file(
                p, v, ArtifactRole.AUDIO, rel + AUDIO_FILE, sha256=md.audio.sha256
            ),
            self.cache.describe_file(
                p, v, ArtifactRole.PROXY, rel + PROXY_FILE, sha256=md.proxy.sha256
            ),
            self.cache.describe_file(
                p, v, ArtifactRole.METADATA, rel + DERIVED_METADATA_FILE
            ),
            self.cache.describe_file(
                p, v, ArtifactRole.SOURCE_MAP, rel + SOURCE_MAP_FILE
            ),
        ]
        for rec, expected in (
            (records[1], md.audio.size_bytes),
            (records[2], md.proxy.size_bytes),
        ):
            if rec.size_bytes != expected:
                raise ArtifactInvalid(
                    detail=f"{rec.path} is {rec.size_bytes} bytes, derive reported {expected}"
                )
        return CacheManifest(
            stage=Stage.DERIVE,
            key_digest=key.digest,
            key_components=key.components(),
            source=SourceIdentity(sha256=record.sha256, size_bytes=record.size_bytes),
            owned_directory=DERIVED_DIR_NAME,
            artifacts=records,
            generation=GenerationInfo(
                started_at=started,
                finished_at=datetime.now(UTC),
                duration_s=round(took_s, 3),
            ),
        )

    # ==================================================================================================
    # invalidation and maintenance
    # ==================================================================================================
    def invalidate(
        self,
        project_id: str,
        video_id: str,
        stage: Stage | None = None,
        *,
        cascade: bool = True,
    ) -> list[str]:
        """Remove cache state so the next request regenerates. Returns what was removed.

        * ``Stage.DERIVE``: deletes the derive manifest, then ``derived/`` (renamed away, then deleted).
        * ``Stage.PROBE``: deletes the probe manifest only. ``metadata.json`` belongs to ingest and is kept;
          the next request re-probes and rewrites it. With ``cascade`` (default) the derived set, which depends
          on the report, is invalidated too.
        * ``None``: both.

        The original is never touched. Waits for any generation in progress (lock order: probe, derive)."""
        self.store.read_record(
            project_id, video_id
        )  # existence and identifier validation
        want_probe = stage in (None, Stage.PROBE)
        want_derive = stage in (None, Stage.DERIVE) or (want_probe and cascade)
        removed: list[str] = []
        probe_lock = (
            self.cache.lock(project_id, video_id, Stage.PROBE) if want_probe else None
        )
        derive_lock = (
            self.cache.lock(project_id, video_id, Stage.DERIVE) if want_derive else None
        )
        try:
            if probe_lock:
                probe_lock.acquire()
            if derive_lock:
                derive_lock.acquire()
            if want_probe:
                if self.cache.delete_manifest(project_id, video_id, Stage.PROBE):
                    removed.append("probe manifest")
                self.cache.clear_pending(project_id, video_id, Stage.PROBE)
            if want_derive:
                if self.cache.delete_manifest(
                    project_id, video_id, Stage.DERIVE
                ):  # first: no manifest, no valid entry
                    removed.append("derive manifest")
                self.cache.clear_pending(project_id, video_id, Stage.DERIVE)
                if self.cache.remove_owned_directory(
                    project_id, video_id, DERIVED_DIR_NAME
                ):
                    removed.append(f"{DERIVED_DIR_NAME}/")
                swept = self.cache.sweep_abandoned(project_id, video_id)
                if swept:
                    removed.append(f"{swept} abandoned directories")
        finally:
            if derive_lock:
                derive_lock.release()
            if probe_lock:
                probe_lock.release()
        log.info(
            "invalidated %s for %s/%s: %s",
            stage.value if stage else "all",
            project_id,
            video_id,
            removed or "nothing",
        )
        return removed

    def sweep(self, project_id: str, video_id: str) -> int:
        """Remove abandoned staging directories (``derived.tmp-*``, ``derived.old-*``) of a video. Safe to
        call at startup or periodically; waits for a running generation first."""
        self.store.read_record(project_id, video_id)
        with self.cache.lock(project_id, video_id, Stage.DERIVE):
            return self.cache.sweep_abandoned(project_id, video_id)


# ---- helpers ---------------------------------------------------------------------------------------------
def _brief(exc: BaseException) -> str:
    if isinstance(exc, ValidationError):
        return f"{exc.error_count()} validation error(s)"
    return f"{type(exc).__name__}: {str(exc)[:120]}"


def _derive_consistency(
    record: VideoRecord,
    manifest: CacheManifest,
    metadata: MediaMetadata,
    source_map: SourceMap,
) -> list[str]:
    """The derived JSON files must describe *this* source and the files the manifest recorded."""
    problems: list[str] = []
    if metadata.source_id != record.video_id or metadata.source.sha256 != record.sha256:
        problems.append("derived metadata.json describes a different source")
    if (
        source_map.source_id != record.video_id
        or source_map.source_sha256 != record.sha256
    ):
        problems.append("source_map.json describes a different source")
    audio = manifest.record(ArtifactRole.AUDIO)
    proxy = manifest.record(ArtifactRole.PROXY)
    if audio is None or proxy is None:
        problems.append("manifest lacks the audio or proxy record")
        return problems
    if metadata.audio.sha256 != audio.sha256 or metadata.proxy.sha256 != proxy.sha256:
        problems.append(
            "derived metadata.json disagrees with the manifest about audio/proxy content"
        )
    return problems
