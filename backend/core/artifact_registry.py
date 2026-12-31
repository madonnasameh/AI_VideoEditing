import importlib

from pydantic import BaseModel

from backend.core.errors import SchemaNotAvailable, UnknownArtifactType

ARTIFACT_TYPE_NAMES: tuple[str, ...] = (
    "probe_report",
    "media_metadata",
    "source_map",
    "transcript",
    "visual_evidence",
    "knowledge_graph",
    "edit_plan",
    "render_report",
    "time_map",
    "qa_report",
)

DUMMY_ARTIFACT_TYPE_NAMES: tuple[str, ...] = (
    "dummy_source",
    "dummy_draft",
    "dummy_result",
)

ALL_ARTIFACT_TYPE_NAMES: tuple[str, ...] = ARTIFACT_TYPE_NAMES + DUMMY_ARTIFACT_TYPE_NAMES


def is_known_artifact_type(name: str) -> bool:
    return name in ALL_ARTIFACT_TYPE_NAMES


def known_artifact_types() -> tuple[str, ...]:
    return ALL_ARTIFACT_TYPE_NAMES


def _person_b_models() -> dict[str, type[BaseModel]]:
    try:
        module = importlib.import_module("backend.core.artifact_models")
    except ModuleNotFoundError:
        return {}
    models = getattr(module, "ARTIFACT_MODELS", {})
    return dict(models) if isinstance(models, dict) else {}


def _dummy_models() -> dict[str, type[BaseModel]]:
    from backend.workers.dummy_stages import DUMMY_ARTIFACT_MODELS

    return dict(DUMMY_ARTIFACT_MODELS)


def get_model(name: str) -> type[BaseModel]:
    if name in DUMMY_ARTIFACT_TYPE_NAMES:
        model = _dummy_models().get(name)
        if model is not None:
            return model
        raise SchemaNotAvailable(f"artifact type '{name}' is known but its model is not available")
    if name in ARTIFACT_TYPE_NAMES:
        model = _person_b_models().get(name)
        if model is not None:
            return model
        raise SchemaNotAvailable(f"artifact type '{name}' is known but its model is not available")
    raise UnknownArtifactType(f"unknown artifact type '{name}'")
