"""Export the derived-media JSON Schemas from the Pydantic models.
Register ``media_metadata`` -> ``MediaMetadata`` and ``source_map`` ->
``SourceMap`` there and ``make schemas`` produces identical files; this script can then be deleted.
"""
import json
import sys
from pathlib import Path
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
from backend.services.media.derive_models import MediaMetadata, SourceMap

REPO_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_DIR = REPO_ROOT / "schemas" / "artifacts"
MODELS = {"media_metadata": MediaMetadata, "source_map": SourceMap}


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
