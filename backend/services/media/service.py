"""Ingestion service: upload handling -> validation -> immutable storage.
Framework-independent (no FastAPI imports). The three concerns stay in separate modules:
``upload`` (receive bytes), ``inspector`` (validate), ``store`` (persist). This class only
sequences them and guarantees cleanup.
"""

from __future__ import annotations
import asyncio
import logging
from collections.abc import AsyncIterable
from datetime import UTC, datetime
from backend.services.media.config import IngestConfig
from backend.services.media.errors import (FileTooLarge, IngestError, ProjectNotFound, StorageError)
from backend.services.media.inspector import inspect_head, inspect_media
from backend.services.media.models import (ProbeReport, UploadResponse, VideoRecord, VideoState)
from backend.services.media.safety import (check_client_filename, new_video_id, validate_project_id, validate_video_id)
from backend.services.media.store import MediaStore
from backend.services.media.upload import receive_stream

log = logging.getLogger(__name__)

# Fallback extensions when a client uploads a file without an extension (or with a stripped filename)
_DEFAULT_EXTENSIONS = {"isobmff": ".mp4", "matroska": ".mkv", "avi": ".avi"}


class MediaIngestService:
    """Orchestrates end-to-end media ingestion into a :class:`MediaStore`.
    Coordinates pre-flight checks, quarantined streaming, media probing,
    atomic persistence, and guaranteed temporary-file cleanup.
    """
    def __init__(self, config: IngestConfig, store: MediaStore) -> None:
        self.config = config
        self.store = store

    def max_body_bytes(self) -> int:
        """Largest acceptable request body: the file limit plus multipart framing overhead"""
        return self.config.limits.max_size_bytes + self.config.multipart_overhead_bytes

    async def ingest(self, project_id: str, client_filename: str | None, chunks: AsyncIterable[bytes],
                     *, content_length: int | None = None) -> tuple[VideoRecord, ProbeReport]:
        """Receive, validate and store one upload. Raises :class:`IngestError` on any failure"""
        limits = self.config.limits

        # --- Phase 1: Fail-fast pre-flight checks (before reading any stream bytes) ---
        validate_project_id(project_id)
        if not self.store.project_exists(project_id):
            raise ProjectNotFound()
        if content_length is not None and content_length > self.max_body_bytes():
            raise FileTooLarge(detail=f"declared length {content_length}")

        name = check_client_filename(client_filename)  # rejects URLs and playlists before reading

        # Ensure enough free disk space exists for the file plus safety reserve
        self.store.ensure_free_space(
            min(content_length or limits.max_size_bytes, self.max_body_bytes()),
            self.config.storage_reserve_bytes,
        )

        # --- Phase 2: Stream to quarantine with early header sniffing ---
        cfg = self.config
        quarantined = await receive_stream(
            chunks,
            store=self.store,
            max_bytes=limits.max_size_bytes,
            # Inspect initial magic bytes mid-stream so disguised/invalid files fail early
            head_inspector=lambda head: inspect_head(head, name.extension, cfg),
        )

        # --- Phase 3: Full media probe & atomic commit with guaranteed cleanup ---
        video_id = new_video_id()
        try:
            # Offload blocking probe and filesystem operations to worker threads so the async event loop is never stalled
            report = await asyncio.to_thread(
                inspect_media,
                quarantined.path,
                extension=name.extension,
                source_id=video_id,
                display_name=name.display_name,
                sha256=quarantined.sha256,
                size_bytes=quarantined.size_bytes,
                cfg=cfg,
            )
            record = await asyncio.to_thread(
                self._store, project_id, video_id, quarantined.path, name.extension, report
            )
            return record, report
        finally:
            # Always clean up the quarantine path. If `_store` succeeded, the file was already moved into permanent storage, making this a safe no-op.
            await asyncio.to_thread(self.store.discard_quarantine, quarantined.path)

    def _store(self, project_id, video_id, quarantine_path, extension, report) -> VideoRecord:
        """Move the quarantined file into permanent storage and persist its metadata.
        Rolls back the entire video directory if metadata or record serialization fails.
        """
        # Prefer the sniffed container's canonical extension when the client sent none
        extension = extension or _default_extension(report)
        file_name, _ = self.store.commit_original(project_id, video_id, quarantine_path, extension)

        record = VideoRecord(
            video_id=video_id,
            project_id=project_id,
            state=VideoState.ORIGINAL_STORED,
            display_name=report.file_name,
            size_bytes=report.size_bytes,
            sha256=report.sha256,
            container_class=report.container_class,
            original_file=file_name,
            created_at=datetime.now(UTC),
        )
        try:
            # `video.json` is written last: its presence acts as the atomic commit marker indicating that all artifacts for this video are complete.
            self.store.write_metadata(project_id, video_id, report)
            self.store.write_record(record)
        except BaseException as exc:
            # Catch BaseException (including CancelledError) so half-written directories are never left behind on unexpected interruption
            self.store.remove_video(project_id, video_id)
            if isinstance(exc, IngestError):
                raise
            if isinstance(exc, OSError):
                raise StorageError(detail=str(exc)) from exc
            raise

        return record

    def get_record(self, project_id: str, video_id: str) -> VideoRecord:
        """Validate identifiers and load the persisted :class:`VideoRecord`"""
        validate_project_id(project_id)
        validate_video_id(video_id)
        return self.store.read_record(project_id, video_id)


def _default_extension(report: ProbeReport) -> str:
    """Return the canonical file extension for the detected container class"""
    return _DEFAULT_EXTENSIONS[report.container_class.value]


def to_response(record: VideoRecord, report: ProbeReport) -> UploadResponse:
    """Build the API response. Deliberately contains no filesystem paths."""
    video = report.video_streams[0]
    audio = next(a for a in report.audio_streams if a.index == report.selected_audio_index)
    return UploadResponse(
        video_id=record.video_id,
        project_id=record.project_id,
        state=record.state,
        display_name=record.display_name,
        size_bytes=record.size_bytes,
        sha256=record.sha256,
        container=report.container,
        duration_ms=report.duration_ms,
        video_codec=video.codec,
        width=video.width,
        height=video.height,
        audio_codec=audio.codec,
        audio_sample_rate=audio.sample_rate,
        audio_channels=audio.channels,
        warnings=report.warnings,
        created_at=record.created_at,
    )
