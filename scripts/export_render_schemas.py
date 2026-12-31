"""Export the Phase 3 JSON Schemas from the Pydantic models (ADR 0003).

``scripts/export_schemas.py`` writes the same files for ``edit_plan``, ``render_report`` and ``time_map``, because those
models are in ``ARTIFACT_MODELS``. ``render_report_failed`` is only exported here, because the report of a failed
render is not an artifact type (decision 0024).
"""

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
from backend.services.render.models import EditPlan
from backend.services.render.report import FailedRenderReport, RenderReport
from backend.services.render.time_map import TimeMap

SCHEMA_DIR = REPO_ROOT / "schemas" / "artifacts"
MODELS = {
    "edit_plan": EditPlan,
    "render_report": RenderReport,
    "render_report_failed": FailedRenderReport,
    "time_map": TimeMap,
}


def schema_text(name: str) -> str:
    """Return the JSON Schema of one artifact, formatted like the other exported files."""
    schema = MODELS[name].model_json_schema()
    return json.dumps(schema, indent=2, ensure_ascii=False, sort_keys=True) + "\n"


if __name__ == "__main__":
    for name in MODELS:
        path = SCHEMA_DIR / f"{name}.schema.json"
        path.write_text(schema_text(name), encoding="utf-8", newline="\n")
        sys.stdout.write(f"{path.relative_to(REPO_ROOT)}\n")
