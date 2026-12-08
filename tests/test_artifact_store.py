import json

import pytest

from backend.core.artifact_store import ArtifactStore
from backend.core.errors import ArtifactIntegrityError, ArtifactValidationError
from backend.workers.dummy_stages import DummyDraft, DummySource


@pytest.fixture
def store(tmp_path):
    return ArtifactStore(tmp_path)


def test_round_trip_with_arabic_text(store):
    record = store.write(
        "p_test",
        "dummy_collect",
        "dummy_source",
        DummySource(title="محاضرة", text="مرحبا بالعالم", lang="ar", items=["أ"]),
    )
    loaded = store.read("p_test", "dummy_collect", "dummy_source")
    assert loaded.data.text == "مرحبا بالعالم"
    assert loaded.data.title == "محاضرة"
    assert loaded.meta["content_sha256"] == record.meta["content_sha256"]
    assert loaded.meta["schema_version"] == "1"


def test_invalid_data_raises_and_leaves_no_file(store, tmp_path):
    with pytest.raises(ArtifactValidationError):
        store.write("p_test", "dummy_collect", "dummy_source", {"title": "x"})
    assert not list((tmp_path / "p_test").rglob("*.json"))


def test_tampering_is_detected(store):
    record = store.write(
        "p_test",
        "dummy_collect",
        "dummy_source",
        DummySource(title="t", text="hello", lang="en"),
    )
    document = json.loads(record.path.read_text(encoding="utf-8"))
    document["data"]["text"] = "tampered"
    record.path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ArtifactIntegrityError):
        store.read("p_test", "dummy_collect", "dummy_source")


def test_versions_increase_and_latest(store):
    first = store.write(
        "p_test", "dummy_collect", "dummy_source", DummySource(title="t", text="one")
    )
    second = store.write(
        "p_test", "dummy_collect", "dummy_source", DummySource(title="t", text="two")
    )
    assert first.version == 1
    assert second.version == 2
    assert store.latest("p_test", "dummy_collect", "dummy_source").data.text == "two"


def test_no_tmp_left_after_success(store, tmp_path):
    store.write("p_test", "dummy_collect", "dummy_source", DummySource(title="t", text="x"))
    assert not list(tmp_path.rglob("*.tmp"))


def test_upstream_and_metrics_in_meta(store):
    record = store.write(
        "p_test",
        "dummy_draft",
        "dummy_draft",
        DummyDraft(title="t", text="x"),
        upstream=[{"artifact_id": "a_1", "content_sha256": "abc"}],
        metrics={"duration_ms": 12, "cache_hit": False, "peak_rss_mb": None},
    )
    assert record.meta["upstream"] == [{"artifact_id": "a_1", "content_sha256": "abc"}]
    assert record.meta["metrics"]["duration_ms"] == 12
    assert record.meta["project_id"] == "p_test"
    assert record.meta["stage_id"] == "dummy_draft"
