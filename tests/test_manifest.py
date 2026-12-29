from pathlib import Path

import pytest
import yaml

from backend.core.errors import ManifestError
from backend.core.manifest import load_manifest

REPO_ROOT = Path(__file__).resolve().parents[1]


def write_manifest(tmp_path, stages):
    path = tmp_path / "pipeline.yaml"
    path.write_text(yaml.safe_dump({"name": "test", "stages": stages}), encoding="utf-8")
    return path


def stage(stage_id, inputs, outputs, **overrides):
    data = {
        "id": stage_id,
        "description": "",
        "inputs": inputs,
        "outputs": outputs,
        "tools": [],
        "validation": [],
        "requires_approval": False,
        "max_revisions": 1,
        "timeout_seconds": 10,
        "cache_key_fields": [],
    }
    data.update(overrides)
    return data


def test_both_pipelines_load():
    lecture = load_manifest(REPO_ROOT / "pipeline_defs" / "lecture-edit.yaml")
    dummy = load_manifest(REPO_ROOT / "pipeline_defs" / "dummy.yaml")
    assert [s.id for s in lecture.ordered_stages()] == [
        "ingest",
        "derive_media",
        "speech",
        "visual",
        "understanding",
        "planning",
        "render",
        "qa",
    ]
    assert [s.id for s in dummy.ordered_stages()] == [
        "dummy_collect",
        "dummy_draft",
        "dummy_finish",
    ]


def test_render_takes_only_edit_plan_as_input():
    manifest = load_manifest(REPO_ROOT / "pipeline_defs" / "lecture-edit.yaml")
    assert manifest.get_stage("render").inputs == ["edit_plan"]


def test_every_stage_declares_at_least_one_output():
    for name in ("lecture-edit.yaml", "dummy.yaml"):
        manifest = load_manifest(REPO_ROOT / "pipeline_defs" / name)
        for stage in manifest.ordered_stages():
            assert stage.outputs, f"{name}:{stage.id}"


def test_duplicate_stage_ids_rejected(tmp_path):
    path = write_manifest(
        tmp_path,
        [stage("a", [], ["dummy_source"]), stage("a", [], ["dummy_draft"])],
    )
    with pytest.raises(ManifestError, match="duplicate stage id"):
        load_manifest(path)


def test_unknown_artifact_type_rejected(tmp_path):
    path = write_manifest(tmp_path, [stage("a", [], ["nope"])])
    with pytest.raises(ManifestError, match="unknown artifact type"):
        load_manifest(path)


def test_missing_input_rejected(tmp_path):
    path = write_manifest(tmp_path, [stage("a", ["dummy_source"], ["dummy_draft"])])
    with pytest.raises(ManifestError, match="not produced by an earlier stage"):
        load_manifest(path)


def test_double_producer_rejected(tmp_path):
    path = write_manifest(
        tmp_path,
        [stage("a", [], ["dummy_source"]), stage("b", [], ["dummy_source"])],
    )
    with pytest.raises(ManifestError, match="produced by both"):
        load_manifest(path)


@pytest.mark.parametrize("timeout", [0, -5])
def test_bad_timeout_rejected(tmp_path, timeout):
    path = write_manifest(tmp_path, [stage("a", [], ["dummy_source"], timeout_seconds=timeout)])
    with pytest.raises(ManifestError):
        load_manifest(path)


def test_negative_max_revisions_rejected(tmp_path):
    path = write_manifest(tmp_path, [stage("a", [], ["dummy_source"], max_revisions=-1)])
    with pytest.raises(ManifestError):
        load_manifest(path)


def test_empty_outputs_rejected(tmp_path):
    path = write_manifest(tmp_path, [stage("a", [], [])])
    with pytest.raises(ManifestError, match="at least one output"):
        load_manifest(path)
