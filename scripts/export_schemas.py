import json
from pathlib import Path

from backend.core.artifact_models import ARTIFACT_MODELS
from backend.services.media.cache_models import CacheManifest, PendingMarker

REPO_ROOT = Path(__file__).resolve().parents[1]


SCHEMA_MODELS = {
    **ARTIFACT_MODELS,
    "cache_manifest": CacheManifest,
    "cache_pending": PendingMarker,
}


def export_schemas(root: Path = REPO_ROOT) -> list[Path]:
    target = root / "schemas" / "artifacts"
    target.mkdir(parents=True, exist_ok=True)
    written = []
    for name, model in sorted(SCHEMA_MODELS.items()):
        path = target / f"{name}.schema.json"
        text = json.dumps(model.model_json_schema(), indent=2, ensure_ascii=False, sort_keys=True)
        path.write_text(text + "\n", encoding="utf-8")
        written.append(path)
    return written


if __name__ == "__main__":
    for file in export_schemas():
        print(file.relative_to(REPO_ROOT))
