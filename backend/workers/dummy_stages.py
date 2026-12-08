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


def _language(config: dict) -> str:
    value = config.get("language")
    return value if value in ("ar", "en") else "und"


def _items(config: dict) -> list[str]:
    value = config.get("items")
    return [str(item) for item in value] if isinstance(value, list) else []


def run_dummy_collect(ctx) -> dict[str, BaseModel]:
    text = str(ctx.config.get("text") or "مرحبا بالعالم hello world")
    return {
        "dummy_source": DummySource(
            title=str(ctx.config.get("title") or "Dummy lecture"),
            text=text,
            lang=_language(ctx.config),
            items=_items(ctx.config),
        )
    }


def run_dummy_draft(ctx) -> dict[str, BaseModel]:
    source = ctx.inputs["dummy_source"]
    text = str(ctx.config.get("draft_text") or f"draft: {source.text}")
    return {
        "dummy_draft": DummyDraft(
            title=source.title,
            text=text,
            lang=source.lang,
            items=list(source.items),
        )
    }


def run_dummy_finish(ctx) -> dict[str, BaseModel]:
    draft = ctx.inputs["dummy_draft"]
    return {
        "dummy_result": DummyResult(
            title=draft.title,
            text=f"result: {draft.text}",
            lang=draft.lang,
            items=list(draft.items),
        )
    }


def register_dummy_stages() -> None:
    from backend.workers.runner import register_stage

    register_stage("dummy_collect", run_dummy_collect, "1")
    register_stage("dummy_draft", run_dummy_draft, "1")
    register_stage("dummy_finish", run_dummy_finish, "1")
