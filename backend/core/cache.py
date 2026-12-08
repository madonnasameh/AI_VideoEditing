import hashlib
import json
from typing import Any


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def content_sha256(data: Any) -> str:
    return hashlib.sha256(canonical_json(data).encode("utf-8")).hexdigest()


def cache_key(
    stage_id: str,
    impl_version: str,
    upstream_hashes: Any,
    config: dict,
    cache_key_fields: list[str] | tuple[str, ...],
) -> str:
    selected = {field: config.get(field) for field in cache_key_fields}
    parts = {
        "stage_id": stage_id,
        "impl_version": impl_version,
        "upstream_hashes": upstream_hashes,
        "config": selected,
    }
    return content_sha256(parts)
