from typing import Literal

from pydantic import BaseModel, ConfigDict

# Test-only stand-in artifacts. Real artifact models belong to Person B.
Language = Literal["ar", "en", "und"]


class _DummyArtifact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    text: str
    lang: Language = "und"
    items: list[str] = []


class DummySource(_DummyArtifact):
    pass


class DummyDraft(_DummyArtifact):
    pass


class DummyResult(_DummyArtifact):
    pass


DUMMY_ARTIFACT_MODELS: dict[str, type[BaseModel]] = {
    "dummy_source": DummySource,
    "dummy_draft": DummyDraft,
    "dummy_result": DummyResult,
}
