"""Export the Phase 3 JSON Schemas from the Pydantic models (ADR 0003).

``scripts/export_schemas.py`` writes the same ``edit_plan`` and ``render_report`` files, because those
models are in ``ARTIFACT_MODELS``. Once ``time_map`` is registered there too, this script can be deleted.
"""

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
from backend.services.render.models import EditPlan
from backend.services.render.report import RenderReport
from backend.services.render.time_map import TimeMap

SCHEMA_DIR = REPO_ROOT / "schemas" / "artifacts"
MODELS = {"edit_plan": EditPlan, "render_report": RenderReport, "time_map": TimeMap}


def schema_text(name: str) -> str:
    """Return the JSON Schema of one artifact, formatted like the other exported files."""
    schema = MODELS[name].model_json_schema()
    return json.dumps(schema, indent=2, ensure_ascii=False, sort_keys=True) + "\n"


if __name__ == "__main__":
    for name in MODELS:
        path = SCHEMA_DIR / f"{name}.schema.json"
        path.write_text(schema_text(name), encoding="utf-8", newline="\n")
        sys.stdout.write(f"{path.relative_to(REPO_ROOT)}\n")
