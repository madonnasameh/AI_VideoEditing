import sys
import types

import pytest
from pydantic import BaseModel

from backend.core.artifact_registry import ARTIFACT_TYPE_NAMES, get_model
from backend.core.errors import SchemaNotAvailable, UnknownArtifactType
from backend.workers.dummy_stages import DummyDraft, DummyResult, DummySource


def test_dummy_types_resolve():
    assert get_model("dummy_source") is DummySource
    assert get_model("dummy_draft") is DummyDraft
    assert get_model("dummy_result") is DummyResult


def test_real_type_without_model_raises_schema_not_available(monkeypatch):
    monkeypatch.delitem(sys.modules, "backend.core.artifact_models", raising=False)
    for name in ARTIFACT_TYPE_NAMES:
        with pytest.raises(SchemaNotAvailable):
            get_model(name)


def test_unknown_name_raises():
    with pytest.raises(UnknownArtifactType):
        get_model("not_a_real_type")


def test_models_in_artifact_models_are_picked_up(monkeypatch):
    class FakeProbeReport(BaseModel):
        title: str

    module = types.ModuleType("backend.core.artifact_models")
    module.ARTIFACT_MODELS = {"probe_report": FakeProbeReport}
    monkeypatch.setitem(sys.modules, "backend.core.artifact_models", module)

    assert get_model("probe_report") is FakeProbeReport
