"""Export the ``probe_report`` JSON Schema from the Pydantic model (ADR 0003).

Standalone because ``scripts/export_schemas.py`` needs ``backend.core.artifact_models.ARTIFACT_MODELS``.
Once ``ARTIFACT_MODELS["probe_report"]`` is ``backend.services.media.models.ProbeReport`` the regular
``make schemas`` produces the identical file (same serialization as export_schemas.py), and this
script can be deleted.
"""

import json
import sys
from pathlib import Path
# Ensure the repository root (ReFrame-full/) is on sys.path when run directly from scripts/
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
from backend.services.media.models import ProbeReport

SCHEMA_PATH = REPO_ROOT / "schemas" / "artifacts" / "probe_report.schema.json"


def schema_text() -> str:
    return (
        json.dumps(
            ProbeReport.model_json_schema(),
            indent=2,
            ensure_ascii=False,
            sort_keys=True,
        )
        + "\n"
    )


if __name__ == "__main__":
    SCHEMA_PATH.parent.mkdir(parents=True, exist_ok=True)
    SCHEMA_PATH.write_text(schema_text(), encoding="utf-8")
    print(SCHEMA_PATH.relative_to(REPO_ROOT))
