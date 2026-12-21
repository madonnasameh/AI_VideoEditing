import sys
import types

import pytest
from pydantic import BaseModel

from backend.core import artifact_registry
from backend.core.artifact_registry import ARTIFACT_TYPE_NAMES, get_model
from backend.core.errors import SchemaNotAvailable, UnknownArtifactType
from backend.workers.dummy_stages import DummyDraft, DummyResult, DummySource


def test_dummy_types_resolve():
    assert get_model("dummy_source") is DummySource
    assert get_model("dummy_draft") is DummyDraft
    assert get_model("dummy_result") is DummyResult


def test_real_artifact_types_resolve_to_pydantic_models():
    for name in ARTIFACT_TYPE_NAMES:
        model = get_model(name)
        assert isinstance(model, type)
        assert issubclass(model, BaseModel)


def test_unknown_name_raises():
    with pytest.raises(UnknownArtifactType):
        get_model("not_a_real_type")


def test_missing_model_module_falls_back_to_schema_not_available(monkeypatch):
    real_import_module = artifact_registry.importlib.import_module

    def fake_import_module(name, package=None):
        if name == "backend.core.artifact_models":
            raise ModuleNotFoundError(name)
        return real_import_module(name, package)

    monkeypatch.setattr(artifact_registry.importlib, "import_module", fake_import_module)
    for name in ARTIFACT_TYPE_NAMES:
        with pytest.raises(SchemaNotAvailable):
            get_model(name)


def test_models_in_artifact_models_are_picked_up(monkeypatch):
    class FakeProbeReport(BaseModel):
        title: str

    module = types.ModuleType("backend.core.artifact_models")
    module.ARTIFACT_MODELS = {"probe_report": FakeProbeReport}
    monkeypatch.setitem(sys.modules, "backend.core.artifact_models", module)

    assert get_model("probe_report") is FakeProbeReport
