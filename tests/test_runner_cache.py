"""When the runner may use a cached result (decision 0025)."""

from __future__ import annotations

from typing import Any

import pytest

from backend.workers import runner as runner_module
from backend.workers.dummy_stages import run_dummy_collect
from backend.workers.runner import StageContext, StageRunner, register_stage

STAGE = "dummy_collect"


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep stages that a test registers out of the other tests."""
    monkeypatch.setattr(runner_module, "_REGISTRY", dict(runner_module._REGISTRY))
    monkeypatch.setattr(runner_module, "_HOOKS", dict(runner_module._HOOKS))


def test_older_result_with_the_same_key_is_not_used(
    conn, data_dir, dummy_manifest, project, runner
):
    def run(text: str) -> tuple[str, str]:
        stage_runner = StageRunner(conn, dummy_manifest, data_dir, config={"text": text})
        result = stage_runner.run_stage(project["id"], STAGE)
        return result.status, stage_runner.store.latest(
            project["id"], STAGE, "dummy_source"
        ).data.text

    dummy_manifest.get_stage(STAGE).max_revisions = 5
    assert run("A") == ("completed", "A")
    assert run("B") == ("completed", "B")
    assert run("A") == ("completed", "A")  # was a cache hit that returned B
    assert run("A") == ("cached", "A")
    assert run("A") == ("cached", "A")  # a cached run counts as the latest one too


def test_artifact_of_an_unfinished_run_is_not_used(runner, project):
    runner.run_stage(project["id"], STAGE)
    # What a crash leaves if it comes after the artifact was written and before the run was completed.
    runner.store.write(project["id"], STAGE, "dummy_source", {"title": "t", "text": "other"})
    assert runner.run_stage(project["id"], STAGE).status == "completed"


def test_cache_facts_are_part_of_the_key(registry, runner, project):
    facts = {"text": "v1"}
    seen: list[Any] = []

    def impl(ctx: StageContext):
        seen.append((ctx.config.get("text"), ctx.data_dir))
        return run_dummy_collect(ctx)

    register_stage(STAGE, impl, cache_facts=lambda ctx: dict(facts))
    assert runner.run_stage(project["id"], STAGE).status == "completed"
    assert runner.run_stage(project["id"], STAGE).status == "cached"
    facts["text"] = "v2"
    assert runner.run_stage(project["id"], STAGE).status == "completed"
    assert seen == [(None, runner.data_dir)] * 2  # facts do not leak into the config


def test_damaged_outputs_are_not_used(registry, runner, project):
    intact = [True]
    register_stage(STAGE, run_dummy_collect, outputs_intact=lambda ctx, outputs: intact[0])
    runner.run_stage(project["id"], STAGE)
    assert runner.run_stage(project["id"], STAGE).status == "cached"
    intact[0] = False
    assert runner.run_stage(project["id"], STAGE).status == "completed"
