"""Stable, small entry point for other phases (speech, visual) to obtain Phase 2 media.
Downstream code should use this module instead of touching ``derived/`` or ``metadata.json`` directly.
Everything here is a thin layer over :class:`CachedMediaService`; it adds no new behaviour except
convenience (project creation, file ingest) and timestamp conversion helpers.
All conversion helpers use integer milliseconds on the source (original) timeline, matching ADR 0002.
Typical use::

    ws = MediaWorkspace(Path("projects"))
    video_id = ws.ingest_file("demo", Path("lecture.mp4"))   # once per lecture
    media = ws.media("demo", video_id)                       # cached; generated on first call
    run_asr(media.audio_path)                                # mono 16 kHz WAV
    t_source_ms = media.wav_ms_to_source_ms(word_start_ms)

All methods are blocking (FFmpeg). From async code, call them via ``asyncio.to_thread``.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

from backend.services.media.cache_config import CacheConfig
from backend.services.media.cache_service import CachedDerived, CachedMediaService
from backend.services.media.config import DeriveConfig, IngestConfig
from backend.services.media.errors import IngestError, SourceModified
from backend.services.media.models import VideoRecord
from backend.services.media.safety import validate_project_id
from backend.services.media.service import MediaIngestService
from backend.services.media.store import MediaStore

_READ_CHUNK_BYTES = 1024 * 1024


@dataclass(frozen=True, slots=True)
class MediaHandle:
    """What a downstream stage needs from Phase 2, with the timestamp rules attached."""

    project_id: str
    video_id: str
    audio_path: Path
    """Mono 16 kHz 16-bit PCM WAV of the selected audio stream (ASR input)."""
    proxy_path: Path
    """H.264/AAC proxy, upright, square pixels, height <= 720 (visual analysis and browser playback)."""
    source_duration_ms: int
    audio_offset_ms: int
    """``source_ms = wav_ms + audio_offset_ms``."""
    proxy_video_offset_ms: int
    """``source_ms = proxy_video_ms + proxy_video_offset_ms``."""
    proxy_width: int
    proxy_height: int
    scale_x: float
    """``proxy_x = source_display_x * scale_x`` (displayed, i.e. upright, source coordinates)."""
    scale_y: float
    frame_timing_preserved: bool | None
    """``False``: proxy frame times differ from the source beyond tolerance; frame-accurate work needs care.
    ``None``: not checked."""
    cache_key_digest: str
    """Digest of the derive cache entry. Use as ``upstream={"derive": digest}`` in your own cache keys."""
    reused: bool
    """``True`` if the entry came from the cache, ``False`` if this call generated it."""
    original_path: Path | None = None
    """The immutable original. Read-only, and **not** verified by having this path: a renderer must call
    :meth:`MediaWorkspace.verify_original_for_render` instead. ``None`` only in hand-built handles."""

    # ---- time conversion -------------------------------------------------------------------------------
    def wav_ms_to_source_ms(self, wav_ms: int) -> int:
        """Convert a position in ``audio.wav`` to the source timeline."""
        return _check_ms(wav_ms) + self.audio_offset_ms

    def source_ms_to_wav_ms(self, source_ms: int) -> int:
        """Inverse of :meth:`wav_ms_to_source_ms` (may be negative before the audio starts)."""
        return _check_ms(source_ms) - self.audio_offset_ms

    def proxy_ms_to_source_ms(self, proxy_ms: int) -> int:
        """Convert a position in the proxy video to the source timeline."""
        return _check_ms(proxy_ms) + self.proxy_video_offset_ms

    def source_ms_to_proxy_ms(self, source_ms: int) -> int:
        return _check_ms(source_ms) - self.proxy_video_offset_ms

    def proxy_xy_to_source(self, x: float, y: float) -> tuple[float, float]:
        """Convert proxy pixel coordinates (e.g. an OCR box corner) to displayed source pixels."""
        return x / self.scale_x, y / self.scale_y

    def source_xy_to_proxy(self, x: float, y: float) -> tuple[float, float]:
        return x * self.scale_x, y * self.scale_y


def _check_ms(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"timestamps are integer milliseconds, got {type(value).__name__}")
    return value


def handle_from_derived(
    project_id: str, video_id: str, derived: CachedDerived, *, original_path: Path | None = None
) -> MediaHandle:
    """Build a :class:`MediaHandle` from a service result."""
    sm = derived.source_map
    ft = sm.frame_timing
    return MediaHandle(
        project_id=project_id,
        video_id=video_id,
        audio_path=derived.audio_path,
        proxy_path=derived.proxy_path,
        source_duration_ms=sm.source_duration_ms,
        audio_offset_ms=sm.audio_wav.offset_ms,
        proxy_video_offset_ms=sm.proxy_video.offset_ms,
        proxy_width=sm.proxy_geometry.width,
        proxy_height=sm.proxy_geometry.height,
        scale_x=sm.proxy_geometry.scale_x,
        scale_y=sm.proxy_geometry.scale_y,
        frame_timing_preserved=None if ft is None else ft.preserved,
        cache_key_digest=derived.key_digest,
        reused=derived.hit,
        original_path=original_path,
    )


class MediaWorkspace:
    """One projects root: create projects, ingest originals, and obtain cached derived media.

    Build **one instance per process**; it owns the cache service and its in-process locks.
    """

    def __init__(
        self,
        projects_root: Path,
        *,
        ingest_cfg: IngestConfig | None = None,
        derive_cfg: DeriveConfig | None = None,
        cache_cfg: CacheConfig | None = None,
    ) -> None:
        self.ingest_cfg = ingest_cfg or IngestConfig()
        self.derive_cfg = derive_cfg or DeriveConfig()
        self.store = MediaStore(Path(projects_root))
        self._ingest = MediaIngestService(self.ingest_cfg, self.store)
        self.cache = CachedMediaService(self.store, self.ingest_cfg, self.derive_cfg, cache_cfg)

    # ---- projects and ingest -----------------------------------------------------------------------------
    def ensure_project(self, project_id: str) -> None:
        """Create the project directory if missing. Raises ``InvalidIdentifier`` for unsafe ids."""
        validate_project_id(project_id)
        self.store.project_dir(project_id).mkdir(parents=True, exist_ok=True)

    async def aingest_file(self, project_id: str, path: Path) -> VideoRecord:
        """Validate and store a local file as an immutable original. Returns its record (``.video_id``)."""
        path = Path(path)
        if not path.is_file():
            raise FileNotFoundError(path)
        self.ensure_project(project_id)

        async def chunks() -> AsyncIterator[bytes]:
            with path.open("rb") as handle:
                while True:
                    block = await asyncio.to_thread(handle.read, _READ_CHUNK_BYTES)
                    if not block:
                        return
                    yield block

        record, _report = await self._ingest.ingest(
            project_id, path.name, chunks(), content_length=path.stat().st_size
        )
        return record

    def ingest_file(self, project_id: str, path: Path) -> str:
        """Blocking wrapper around :meth:`aingest_file`; returns the new ``video_id``.

        Do not call it from inside a running event loop; use ``await aingest_file`` there.
        Raises :class:`IngestError` subclasses for rejected media (corrupt, unsupported, too large, ...).
        """
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.aingest_file(project_id, path)).video_id
        raise RuntimeError("ingest_file() cannot run inside an event loop; await aingest_file() instead")

    # ---- derived media -------------------------------------------------------------------------------------
    def media(self, project_id: str, video_id: str, *, regenerate: bool = False) -> MediaHandle:
        """Cached derived media for a video; generates it on first use. Blocking and CPU heavy on a miss.

        Raises ``SourceModified`` (fatal, do not retry), ``CacheLockTimeout`` (retryable), or another
        :class:`IngestError`.
        """
        derived = self.cache.derived(project_id, video_id, regenerate=regenerate)
        original = self.cache.original_path(self.store.read_record(project_id, video_id))
        return handle_from_derived(project_id, video_id, derived, original_path=original)

    # ---- original media --------------------------------------------------------------------------------------
    def verify_original_for_render(
        self, project_id: str, video_id: str, *, expected_sha256: str
    ) -> Path:
        """Path of the original, returned only after its content has been checked. Call before every render.

        ``expected_sha256`` is the ``source_sha256`` of the edit plan. It must match the stored video, and the
        whole file is re-hashed. Blocking: takes seconds for a file of several GB. Generates no derived media.

        Raises ``SourceModified`` (fatal, do not render) or another :class:`IngestError`. The file could still
        change after this returns, so a renderer should compare its size and modification time when it ends.
        """
        record = self.store.read_record(project_id, video_id)
        if record.sha256 != expected_sha256:
            raise SourceModified(detail="the edit plan was made for a different source file")
        return self.cache.original_path(self.cache.verify_original(project_id, video_id, deep=True))


__all__ = ["IngestError", "MediaHandle", "MediaWorkspace", "handle_from_derived"]
