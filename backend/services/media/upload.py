"""Streaming upload receiver. Writes an async byte stream into a quarantine file while hashing it
and enforcing the size limit. It knows nothing about media validity: callers may pass a ``head_inspector`` that is
invoked once with the first bytes so spoofed uploads are rejected before the whole body is transferred.
Any failure, including cancellation and client disconnect, deletes the quarantine file.
"""
from __future__ import annotations
import asyncio
import errno
import hashlib
import os
from collections.abc import AsyncIterable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from backend.services.media.errors import (FileTooLarge, InsufficientStorage, MalformedUpload, StorageError)
from backend.services.media.signatures import HEAD_BYTES
from backend.services.media.store import MediaStore


@dataclass(frozen=True)
class QuarantinedUpload:
    """Metadata returned after an upload stream is safely written to quarantine"""
    path: Path
    size_bytes: int
    sha256: str
    inspection: Any = None  # whatever ``head_inspector`` returned (e.g., detected MIME/format)


async def receive_stream(chunks: AsyncIterable[bytes], *, store: MediaStore, max_bytes: int,
                         head_inspector: Callable[[bytes], Any] | None = None, head_bytes: int = HEAD_BYTES) -> QuarantinedUpload:
    """Persist an async byte stream to a quarantine file with live hashing and inspection
    Args:
        chunks: Async iterable yielding extracted file byte chunks
        store: Storage manager responsible for creating and discarding quarantine files
        max_bytes: Maximum allowed size (in bytes) of the extracted file payload
        head_inspector: Optional callback invoked once with the initial ``head_bytes`` of the
            file to validate magic bytes/headers early and abort spoofed uploads.
        head_bytes: Number of leading bytes to buffer before invoking ``head_inspector``

    Returns:
        A :class:`QuarantinedUpload` describing the persisted file, its SHA-256 digest,
        and the result of ``head_inspector``
    Raises:
        FileTooLarge: If the stream exceeds ``max_bytes``
        MalformedUpload: If the upload contains zero bytes (or ``head_inspector`` rejects it)
        InsufficientStorage: If the underlying disk or quota runs out of space
        StorageError: If any other disk I/O failure occurs
    """
    path, handle = store.open_quarantine()
    hasher = hashlib.sha256()
    size = 0
    head = bytearray()
    inspected = False
    inspection: Any = None

    try:
        async for chunk in chunks:
            if not chunk:
                continue

            # Enforce the extracted file size limit before writing to disk
            size += len(chunk)
            if size > max_bytes:
                raise FileTooLarge(detail=f"received more than {max_bytes} bytes")

            hasher.update(chunk)  # Hash incrementally to avoid re-reading the file from disk later

            # Buffer leading bytes and run early magic-byte validation once enough arrive
            if head_inspector is not None and not inspected:
                head.extend(chunk[: head_bytes - len(head)])
                if len(head) >= head_bytes:
                    inspection = head_inspector(bytes(head))
                    inspected = True
            await _disk(handle.write, chunk)

        if size == 0:
            raise MalformedUpload(detail="empty upload")

        # Handle valid files whose total size is smaller than `head_bytes`
        if head_inspector is not None and not inspected:
            inspection = head_inspector(bytes(head))

        # Ensure all bytes are flushed to the physical disk before handing off the path
        await _disk(_flush_and_sync, handle)
        await _disk(handle.close)
        return QuarantinedUpload(path, size, hasher.hexdigest(), inspection)
    except BaseException:  # includes CancelledError and client disconnects
        _cleanup(handle, store, path)
        raise


async def _disk(func: Callable[..., Any], *args: Any) -> Any:
    """Run a blocking disk operation; map only its OSErrors to storage errors.
    Errors raised by the incoming stream (e.g. ConnectionResetError, also an OSError) must
    not be mistaken for storage failures, so they are not caught here.
    """
    try:
        return await asyncio.to_thread(func, *args)
    except OSError as exc:
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            raise InsufficientStorage(detail=str(exc)) from exc
        raise StorageError(detail=str(exc)) from exc


def _flush_and_sync(handle: Any) -> None:
    """Flush Python user-space buffers and force OS-level sync to storage"""
    handle.flush()
    os.fsync(handle.fileno())


def _cleanup(handle: Any, store: MediaStore, path: Path) -> None:
    """Best-effort close and deletion of a failed or aborted quarantine file"""
    try:
        handle.close()
    except Exception:
        pass
    store.discard_quarantine(path)
