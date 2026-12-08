"""Cache settings, kept apart from ``IngestConfig``/``DeriveConfig`` so those stay untouched.
None of these fields is part of a cache key: they change how the cache behaves, not what it holds.
"""
from __future__ import annotations
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field


class CacheConfig(BaseModel):
    """Behaviour of :class:`~backend.services.media.cache_service.CachedMediaService`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # "quick": every artifact must exist and have the recorded size; its SHA-256 is recomputed only when the
    #          modification time differs from the recorded one. JSON artifacts are always parsed.
    # "full":  recompute the SHA-256 of every artifact on every lookup (slow for large proxies).
    verify: Literal["quick", "full"] = "quick"

    # How long a request waits for another worker that is generating the same entry before failing with the
    # retryable CacheLockTimeout. Generation of a long lecture can take hours, hence the large default.
    lock_timeout_s: Annotated[float, Field(gt=0)] = 7_200.0
    lock_poll_interval_s: Annotated[float, Field(gt=0, le=5)] = 0.05

    # Remove ``derived.tmp-*`` / ``derived.old-*`` directories left by killed processes before generating.
    sweep_abandoned: bool = True
