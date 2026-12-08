"""Filesystem storage: quarantine, write-once original commit, atomic JSON writes.
Layout (relative to ``projects_root``)::
    .incoming/<random>.part                              quarantine for in-flight uploads
    <project_id>/media/<video_id>/original/source.<ext>  read-only, write-once
    <project_id>/media/<video_id>/metadata.json          probe_report
    <project_id>/media/<video_id>/video.json             VideoRecord
    <project_id>/media/<video_id>/derived/               audio.wav, proxy.mp4, source_map.json, metadata.json
"""
from __future__ import annotations
import contextlib
import errno
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import time
from typing import BinaryIO
import uuid
from pydantic import BaseModel
from backend.services.media.derive_models import MediaMetadata, SourceMap
from backend.services.media.errors import (
    ArtifactInvalid,
    InsufficientStorage,
    StorageError,
    VideoIdCollision,
    VideoNotFound,
)
from backend.services.media.models import ProbeReport, VideoRecord
from backend.services.media.safety import (
    safe_join,
    validate_project_id,
    validate_video_id,
)

ORIGINAL_DIR = "original"
RECORD_FILE = "video.json"
METADATA_FILE = "metadata.json"
DERIVED_DIR = "derived"
DERIVED_METADATA_FILE = "metadata.json"
SOURCE_MAP_FILE = "source_map.json"


def _unlink_force(path: Path) -> None:
    """Unlink a file even if it has read-only (0o444) permissions on Windows."""
    with contextlib.suppress(OSError):
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    path.unlink()


def _rmtree_force(path: Path) -> None:
    """Recursively remove a directory tree, clearing Windows read-only bits first."""
    if not path.exists() and not path.is_symlink():
        return

    def _handle_exc(func: object, failed_path: str, _exc: BaseException) -> None:
        with contextlib.suppress(OSError):
            os.chmod(failed_path, stat.S_IRUSR | stat.S_IWUSR)
        if callable(func):
            func(failed_path)

    shutil.rmtree(path, onexc=_handle_exc)


def atomic_write_json(path: Path, payload: BaseModel | dict) -> None:
    """Write JSON to a temp file in the same directory, fsync, then atomically replace ``path``."""
    data = payload.model_dump_json(indent=2) if isinstance(payload, BaseModel) else json.dumps(payload, indent=2)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(data + "\n")
            handle.flush()
            # Force OS buffers to physical storage before replacing the target file
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        # Remove the orphaned temp file on any failure or cancellation
        with contextlib.suppress(FileNotFoundError):
            _unlink_force(Path(tmp_name))
        raise


class MediaStore:
    """Manages safe, write-once filesystem storage for project media and metadata.
    Enforces path-traversal safety, isolated staging for in-flight uploads,
    immutable read-only original files, and crash-safe atomic JSON updates.
    """

    def __init__(self, projects_root: Path) -> None:
        self.projects_root = Path(projects_root).resolve()
        self.incoming_dir = self.projects_root / ".incoming"
        self.incoming_dir.mkdir(parents=True, exist_ok=True)
        # Restrict quarantine directory access to the process owner when supported by the host OS/filesystem
        with contextlib.suppress(OSError):
            os.chmod(self.incoming_dir, 0o700)

    # ---- paths ---------------------------------------------------------------------
    def project_dir(self, project_id: str) -> Path:
        """Validate ``project_id`` and return its safe directory path under ``projects_root``"""
        return safe_join(self.projects_root, validate_project_id(project_id))

    def project_exists(self, project_id: str) -> bool:
        """Return ``True`` if the directory for ``project_id`` exists on disk"""
        return self.project_dir(project_id).is_dir()

    def video_dir(self, project_id: str, video_id: str) -> Path:
        """Validate IDs and return the safe directory path for a specific video"""
        media = safe_join(self.project_dir(project_id), "media")
        return safe_join(media, validate_video_id(video_id))

    def original_path(self, project_id: str, video_id: str, file_name: str) -> Path:
        """Return the safe path to the immutable original media file"""
        return safe_join(self.video_dir(project_id, video_id), ORIGINAL_DIR, file_name)

    # ---- capacity ------------------------------------------------------------------
    def ensure_free_space(self, required_bytes: int, reserve_bytes: int) -> None:
        """Verify sufficient disk space exists for an incoming file plus a safety buffer"""
        free = shutil.disk_usage(self.incoming_dir).free
        if free < required_bytes + reserve_bytes:
            raise InsufficientStorage(detail=f"free={free} required={required_bytes}+{reserve_bytes}")

    # ---- quarantine ----------------------------------------------------------------
    def open_quarantine(self) -> tuple[Path, BinaryIO]:
        """Create a new exclusive, owner-only, non-executable quarantine file
        Returns:
            A tuple of ``(quarantine_path, binary_write_stream)``.
        """
        path = self.incoming_dir / f"{uuid.uuid4().hex}.part"
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except OSError as exc:
            raise StorageError(detail=f"cannot create quarantine file: {exc}") from exc
        return path, os.fdopen(fd, "wb")

    def discard_quarantine(self, path: Path) -> None:
        """Delete a quarantine file. Refuses paths outside the quarantine directory."""
        resolved = Path(path).resolve()
        if resolved.parent != self.incoming_dir.resolve():
            raise StorageError(detail="refusing to delete outside quarantine")
        with contextlib.suppress(FileNotFoundError):
            _unlink_force(resolved)

    def purge_stale_quarantine(self, max_age_s: float, *, now: float | None = None) -> int:
        """Remove quarantine files older than ``max_age_s`` (e.g. left by a crash)."""
        cutoff = (time.time() if now is None else now) - max_age_s
        removed = 0
        for entry in self.incoming_dir.glob("*.part"):
            try:
                if entry.is_file() and entry.stat().st_mtime < cutoff:
                    _unlink_force(entry)
                    removed += 1
            except FileNotFoundError:
                continue
        return removed

    # ---- commit --------------------------------------------------------------------
    def commit_original(self, project_id: str, video_id: str, quarantine_path: Path, extension: str) -> tuple[str, Path]:
        """Move a validated upload into permanent, read-only, write-once storage.
        Never overwrites: the video directory must be new and the final link must not
        exist. Returns ``(file_name, absolute_path)``.
        """
        file_name = f"source{extension}"
        video_dir = self.video_dir(project_id, video_id)
        try:
            video_dir.mkdir(parents=True, exist_ok=False)  # Enforce write-once semantics at the directory level
        except FileExistsError as exc:
            raise VideoIdCollision(detail=str(video_dir)) from exc
        except OSError as exc:
            raise self._map_os_error(exc) from exc

        try:
            original_dir = video_dir / ORIGINAL_DIR
            original_dir.mkdir()
            destination = original_dir / file_name
            self._link_no_overwrite(Path(quarantine_path), destination)
            with contextlib.suppress(FileNotFoundError):
                _unlink_force(Path(quarantine_path))
            # Apply 0o444 AFTER unlinking quarantine_path so shared NTFS attributes stay read-only
            os.chmod(destination, 0o444)
        except BaseException:  # Includes CancelledError and client disconnects
            # Rollback: remove the directory and its contents
            with contextlib.suppress(OSError):
                _rmtree_force(video_dir)
            raise
        return file_name, destination

    @staticmethod
    def _link_no_overwrite(source: Path, destination: Path) -> None:
        """Atomically link ``source`` to ``destination`` without overwriting existing files.
        Uses ``os.link`` because it fails atomically with ``FileExistsError`` if
        ``destination`` exists (unlike ``os.replace``). Falls back to an existence
        check plus ``os.rename`` on filesystems that do not support hard links.
        """
        try:
            os.link(source, destination)  # fails with FileExistsError instead of replacing
        except FileExistsError as exc:
            raise StorageError(detail="destination already exists") from exc
        except OSError as exc:
            if exc.errno in (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EXDEV, errno.EMLINK):
                # Filesystem without hard links: fall back to rename after an existence check.
                if destination.exists():
                    raise StorageError(detail="destination already exists") from exc
                try:
                    os.rename(source, destination)
                except OSError as inner:
                    raise MediaStore._map_os_error(inner) from inner
            else:
                raise MediaStore._map_os_error(exc) from exc

    def remove_video(self, project_id: str, video_id: str) -> None:
        """Roll back a partially stored video (used only when the commit itself fails)."""
        with contextlib.suppress(OSError):
            _rmtree_force(self.video_dir(project_id, video_id))

    # ---- JSON ----------------------------------------------------------------------
    def write_json_atomic(self, path: Path, payload: BaseModel | dict) -> None:
        """Write JSON to a temp file in the same directory, fsync, then atomically replace."""
        atomic_write_json(path, payload)

    def write_metadata(self, project_id: str, video_id: str, report: BaseModel) -> None:
        """Atomically write the media probe report to ``metadata.json``"""
        self.write_json_atomic(self.video_dir(project_id, video_id) / METADATA_FILE, report)

    def read_metadata(self, project_id: str, video_id: str) -> ProbeReport:
        """Load ``metadata.json`` and validate it against ``ProbeReport``.

        Downstream stages must read the probe report through this method so an invalid or
        out-of-date artifact is rejected instead of consumed.
        """
        path = self.video_dir(project_id, video_id) / METADATA_FILE
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise VideoNotFound() from exc
        except (OSError, UnicodeDecodeError) as exc:
            raise StorageError(detail=f"cannot read metadata: {exc}") from exc
        try:
            return ProbeReport.model_validate_json(text)
        except ValueError as exc:  # pydantic.ValidationError is a ValueError
            raise ArtifactInvalid(detail=f"metadata.json failed validation: {exc}") from exc

    # ---- derived media -------------------------------------------------------------
    def derived_dir(self, project_id: str, video_id: str) -> Path:
        """Directory holding ``audio.wav``, ``proxy.mp4``, ``source_map.json`` and ``metadata.json``."""
        return safe_join(self.video_dir(project_id, video_id), DERIVED_DIR)

    def derived_exists(self, project_id: str, video_id: str) -> bool:
        return (self.derived_dir(project_id, video_id) / DERIVED_METADATA_FILE).is_file()

    def read_derived_metadata(self, project_id: str, video_id: str) -> MediaMetadata:
        """Load and validate ``derived/metadata.json``."""
        return self._read_model(self.derived_dir(project_id, video_id) / DERIVED_METADATA_FILE, MediaMetadata)

    def read_source_map(self, project_id: str, video_id: str) -> SourceMap:
        """Load and validate ``derived/source_map.json``."""
        return self._read_model(self.derived_dir(project_id, video_id) / SOURCE_MAP_FILE, SourceMap)

    @staticmethod
    def _read_model(path: Path, model):  # type: ignore[no-untyped-def]
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise VideoNotFound() from exc
        except (OSError, UnicodeDecodeError) as exc:
            raise StorageError(detail=f"cannot read {path.name}: {exc}") from exc
        try:
            return model.model_validate_json(text)
        except ValueError as exc:
            raise ArtifactInvalid(detail=f"{path.name} failed validation: {exc}") from exc

    def write_record(self, record: VideoRecord) -> None:
        """Atomically persist a ``VideoRecord`` to ``video.json``"""
        self.write_json_atomic(self.video_dir(record.project_id, record.video_id) / RECORD_FILE, record)

    def read_record(self, project_id: str, video_id: str) -> VideoRecord:
        """Load and validate a ``VideoRecord`` from ``video.json``"""
        path = self.video_dir(project_id, video_id) / RECORD_FILE
        try:
            return VideoRecord.model_validate_json(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise VideoNotFound() from exc

    @staticmethod
    def _map_os_error(exc: OSError) -> Exception:
        """Translate low-level ``OSError`` codes into domain storage exceptions"""
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            return InsufficientStorage(detail=str(exc))
        return StorageError(detail=str(exc))