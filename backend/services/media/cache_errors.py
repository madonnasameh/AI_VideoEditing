"""Cache-specific errors. They extend :class:`IngestError`, so the existing API error mapping applies."""
from __future__ import annotations
from backend.services.media.errors import IngestError


class CacheLockTimeout(IngestError):
    """Another worker held the entry's lock for longer than ``CacheConfig.lock_timeout_s``."""
    code = "CACHE_LOCK_TIMEOUT"
    category = "resource"
    http_status = 503
    retryable = True
    public_message = (
        "The media is being processed by another request. Try again shortly."
    )
