"""Cache-key generation. Pure: no filesystem, no subprocesses, no clock.

A cache key answers one question: *would regenerating this artifact today produce the same result as
the entry on disk?* It is built from everything that can change the result:

========================  =====================================================================
component                 meaning
========================  =====================================================================
``cache_version``         layout/serialization version of this cache (see ``CACHE_FORMAT_VERSION``)
``stage``                 which processing stage (``probe``, ``derive``)
``source``                SHA-256 and size of the original media (its identity)
``stage_version``         version of *our* processing logic; bumped by hand when output changes
``model``                 model identifier/version for ML stages (``None`` in Phase 2)
``tools``                 versions of the external tools that produced the bytes (ffmpeg, ffprobe)
``config``                the configuration fields that influence the output
``parameters``            per-call parameters that are not configuration
``upstream``              digests of the stages this one consumes (derive depends on probe)
========================  =====================================================================

The key is serialised to canonical JSON (sorted keys, no whitespace, ASCII only, no NaN) and hashed with
SHA-256. Canonicalisation is deliberately strict: a value it cannot represent deterministically (a
``datetime``, a ``Path``, an arbitrary object) raises ``TypeError`` rather than being stringified, because a
key that silently depends on ``repr()`` output or memory addresses is a cache that never hits or, worse,
always hits.

Config handling is **deny-list based**. Fields named in ``*_NON_CONTENT_FIELDS`` (timeouts, binary
locations, upload plumbing) cannot change the bytes produced and are left out. Every other field,
including fields added in the future, is part of the key by default. The failure mode of a forgotten field
is a harmless extra regeneration, never a stale hit.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import Enum, StrEnum
from typing import Any

from pydantic import BaseModel

from backend.services.media.config import DeriveConfig, IngestConfig
from backend.services.media.models import ProbeReport

CACHE_FORMAT_VERSION = 1
"""Version of the key serialization and the manifest layout. Bump it when either changes: every
existing entry then reports ``STALE`` and is regenerated."""

PROBE_STAGE_VERSION = "3"
"""Bump when probing/validation logic changes in a way that can alter a ``ProbeReport``."""

DERIVE_STAGE_VERSION = "2"
"""Bump when derive logic changes in a way that can alter any derived artifact (filter graph, codec
settings, verification rules, timing rules). There is no automatic detection: see docs/media-cache.md."""

# Fields that cannot change what is produced. Everything else is keyed.
INGEST_NON_CONTENT_FIELDS = frozenset(
    {
        "ffmpeg_path",
        "ffprobe_path",
        "probe_timeout_s",
        "packet_scan_timeout_s",
        "decode_check_timeout_s",
        "multipart_overhead_bytes",
        "storage_reserve_bytes",
        "quarantine_max_age_s",
    }
)
DERIVE_NON_CONTENT_FIELDS = frozenset(
    {
        "timeout_floor_s",
        "audio_timeout_per_media_s",
        "proxy_timeout_per_media_s",
        "timeout_cap_s",
        "verify_timeout_floor_s",
    }
)

_MAX_EXACT_INT_FLOAT = 2**53


class Stage(StrEnum):
    """Processing stages that own a cache entry."""

    PROBE = "probe"
    DERIVE = "derive"


# ---- canonical serialization ---------------------------------------------------------------------
def canonicalize(value: Any, _path: str = "$") -> Any:
    """Convert ``value`` to plain JSON types in a form that does not depend on process state.

    * ``dict`` keys must be ``str``; sets/frozensets become lists sorted by their canonical encoding
      (iteration order of a set varies between processes because of hash randomisation);
    * enums become their value; Pydantic models become their ``model_dump(mode="python")``;
    * floats must be finite; integral floats collapse to ``int`` so ``2.0`` and ``2`` agree;
    * anything else raises ``TypeError`` naming the offending path.
    """
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, Enum):
        return canonicalize(value.value, _path)
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise TypeError(f"non-finite float at {_path}")
        if value.is_integer() and abs(value) < _MAX_EXACT_INT_FLOAT:
            return int(value)
        return value
    if isinstance(value, BaseModel):
        return canonicalize(value.model_dump(mode="python"), _path)
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError(f"non-string key {key!r} at {_path}")
            out[key] = canonicalize(item, f"{_path}.{key}")
        return out
    if isinstance(value, (list, tuple)):
        return [canonicalize(item, f"{_path}[{i}]") for i, item in enumerate(value)]
    if isinstance(value, (set, frozenset)):
        items = [canonicalize(item, f"{_path}{{}}") for item in value]
        return sorted(items, key=canonical_json)
    raise TypeError(f"cannot canonicalize {type(value).__name__} at {_path}")


def canonical_json(value: Any) -> str:
    """Deterministic JSON text for an already canonical (or canonicalizable) value."""
    return json.dumps(
        canonicalize(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )


def digest_of(value: Any) -> str:
    """SHA-256 hex digest of ``canonical_json(value)``."""
    return hashlib.sha256(canonical_json(value).encode("ascii")).hexdigest()


# ---- the key ---------------------------------------------------------------------------------------
@dataclass(frozen=True)
class CacheKey:
    """Immutable description of one cache entry's inputs. ``digest`` is its identity."""

    stage: Stage
    source_sha256: str
    source_size_bytes: int
    stage_version: str
    config: Mapping[str, Any] = field(default_factory=dict)
    parameters: Mapping[str, Any] = field(default_factory=dict)
    model: Mapping[str, Any] | None = None
    tools: Mapping[str, str | None] = field(default_factory=dict)
    upstream: Mapping[str, str] = field(default_factory=dict)
    cache_version: int = CACHE_FORMAT_VERSION

    def __post_init__(self) -> None:
        if len(self.source_sha256) != 64 or any(
            c not in "0123456789abcdef" for c in self.source_sha256
        ):
            raise ValueError("source_sha256 must be 64 lowercase hex characters")
        if self.source_size_bytes < 0:
            raise ValueError("source_size_bytes must not be negative")
        # Freeze canonical copies so later mutation of the caller's dicts cannot change the key.
        for name in ("config", "parameters", "tools", "upstream"):
            object.__setattr__(
                self, name, canonicalize(getattr(self, name), f"${name}")
            )
        object.__setattr__(
            self,
            "model",
            None if self.model is None else canonicalize(self.model, "$model"),
        )
        object.__setattr__(self, "stage", Stage(self.stage))

    def components(self) -> dict[str, Any]:
        """The canonical JSON-compatible dictionary the digest is computed from."""
        return {
            "cache_version": self.cache_version,
            "stage": self.stage.value,
            "source": {
                "sha256": self.source_sha256,
                "size_bytes": self.source_size_bytes,
            },
            "stage_version": self.stage_version,
            "model": self.model,
            "tools": dict(self.tools),
            "config": dict(self.config),
            "parameters": dict(self.parameters),
            "upstream": dict(self.upstream),
        }

    @property
    def canonical(self) -> str:
        return canonical_json(self.components())

    @property
    def digest(self) -> str:
        return digest_of(self.components())


def diff_components(old: Mapping[str, Any], new: Mapping[str, Any]) -> list[str]:
    """Human-readable differences between two ``components()`` dictionaries, for diagnostics.

    ``["config.proxy_crf: 23 -> 28", "tools.ffmpeg: '6.1.1' -> '7.0'"]``. Empty if they are equal.
    """
    out: list[str] = []

    def walk(a: Any, b: Any, path: str) -> None:
        if isinstance(a, Mapping) and isinstance(b, Mapping):
            for key in sorted(set(a) | set(b)):
                if key not in a:
                    out.append(f"{path}.{key}: <absent> -> {b[key]!r}")
                elif key not in b:
                    out.append(f"{path}.{key}: {a[key]!r} -> <absent>")
                else:
                    walk(a[key], b[key], f"{path}.{key}" if path else key)
        elif a != b:
            out.append(f"{path}: {a!r} -> {b!r}")

    walk(dict(old), dict(new), "")
    return [line.lstrip(".") for line in out]


# ---- stage-specific builders -----------------------------------------------------------------------
def _config_fields(cfg: BaseModel, excluded: Iterable[str]) -> dict[str, Any]:
    skip = set(excluded)
    return {
        name: value
        for name, value in cfg.model_dump(mode="python").items()
        if name not in skip
    }


def ingest_config_fields(cfg: IngestConfig) -> dict[str, Any]:
    """The part of ``IngestConfig`` that can influence probing or verification results."""
    return _config_fields(cfg, INGEST_NON_CONTENT_FIELDS)


def derive_config_fields(cfg: DeriveConfig) -> dict[str, Any]:
    """The part of ``DeriveConfig`` that can influence generated bytes or the verification applied."""
    return _config_fields(cfg, DERIVE_NON_CONTENT_FIELDS)


def probe_key(
    *,
    source_sha256: str,
    source_size_bytes: int,
    ingest_cfg: IngestConfig,
    ffprobe_version: str | None,
    parameters: Mapping[str, Any] | None = None,
) -> CacheKey:
    """Key for the ``probe_report`` entry of one original."""
    return CacheKey(
        stage=Stage.PROBE,
        source_sha256=source_sha256,
        source_size_bytes=source_size_bytes,
        stage_version=PROBE_STAGE_VERSION,
        config=ingest_config_fields(ingest_cfg),
        parameters=dict(parameters or {}),
        tools={"ffprobe": ffprobe_version},
    )


def report_digest(report: ProbeReport) -> str:
    """Digest of the probe report's content (it carries no timestamps, so it is deterministic)."""
    return digest_of(report)


def derive_key(
    *,
    source_sha256: str,
    source_size_bytes: int,
    ingest_cfg: IngestConfig,
    derive_cfg: DeriveConfig,
    report: ProbeReport,
    probe_key_digest: str,
    ffmpeg_version: str | None,
    ffprobe_version: str | None,
    parameters: Mapping[str, Any] | None = None,
) -> CacheKey:
    """Key for the derived media set (audio.wav, proxy.mp4, metadata.json, source_map.json).

    Depends on the probe stage twice: by its key digest (same source and probe configuration) and by the
    content digest of the report that drives stream selection and geometry.
    """
    return CacheKey(
        stage=Stage.DERIVE,
        source_sha256=source_sha256,
        source_size_bytes=source_size_bytes,
        stage_version=DERIVE_STAGE_VERSION,
        config={
            "derive": derive_config_fields(derive_cfg),
            "ingest": ingest_config_fields(ingest_cfg),
        },
        parameters=dict(parameters or {}),
        tools={"ffmpeg": ffmpeg_version, "ffprobe": ffprobe_version},
        upstream={"probe_key": probe_key_digest, "probe_report": report_digest(report)},
    )
