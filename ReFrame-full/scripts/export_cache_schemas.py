"""Export the cache JSON Schemas from the Pydantic models (ADR 0003).

Standalone for the same reason as ``export_derived_schemas.py``: ``scripts/export_schemas.py`` needs
``ARTIFACT_MODELS``. Register ``cache_manifest`` -> ``CacheManifest`` and ``cache_pending`` ->
``PendingMarker`` there and ``make schemas`` produces identical files; this script can then be deleted.
"""

import json
from pathlib import Path
import sys
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
from backend.services.media.cache_models import CacheManifest, PendingMarker

SCHEMA_DIR = REPO_ROOT / "schemas" / "artifacts"
MODELS = {"cache_manifest": CacheManifest, "cache_pending": PendingMarker}


def schema_text(name: str) -> str:
    return (
        json.dumps(
            MODELS[name].model_json_schema(),
            indent=2,
            ensure_ascii=False,
            sort_keys=True,
        )
        + "\n"
    )


if __name__ == "__main__":
    SCHEMA_DIR.mkdir(parents=True, exist_ok=True)
    for name in MODELS:
        path = SCHEMA_DIR / f"{name}.schema.json"
        path.write_text(schema_text(name), encoding="utf-8")
        print(path.relative_to(REPO_ROOT))
