"""Pydantic models of the real artifacts, read by ``artifact_registry.get_model``.

Only types with a finished model are listed. The others still raise ``SchemaNotAvailable``.
"""

from __future__ import annotations

from pydantic import BaseModel

from backend.services.media.derive_models import MediaMetadata, SourceMap
from backend.services.media.models import ProbeReport
from backend.services.render.models import EditPlan
from backend.services.render.report import RenderReport
from backend.services.render.time_map import TimeMap

ARTIFACT_MODELS: dict[str, type[BaseModel]] = {
    "probe_report": ProbeReport,
    "media_metadata": MediaMetadata,
    "source_map": SourceMap,
    "edit_plan": EditPlan,
    "render_report": RenderReport,
    "time_map": TimeMap,
}
