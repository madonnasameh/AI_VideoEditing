import re

import pytest

from backend import cli


@pytest.fixture
def env_dir(data_dir, monkeypatch):
    monkeypatch.setenv("LECTURE_EDITOR_DATA_DIR", str(data_dir))
    return data_dir


def test_cli_full_dummy_flow(env_dir, capsys):
    assert cli.main(["new", "Demo lecture", "--pipeline", "dummy"]) == 0
    project_id = re.search(r"p_[0-9a-f]{10}", capsys.readouterr().out).group(0)

    assert cli.main(["run", project_id]) == 0
    out = capsys.readouterr().out
    assert "dummy_collect: completed" in out
    assert "dummy_finish: awaiting_approval" in out

    assert cli.main(["approve", project_id, "dummy_draft", "--by", "alice"]) == 0
    assert "approved dummy_draft by alice" in capsys.readouterr().out

    assert cli.main(["run", project_id]) == 0
    out = capsys.readouterr().out
    assert "dummy_finish: completed" in out

    assert cli.main(["status", project_id]) == 0
    out = capsys.readouterr().out
    assert f"project {project_id}" in out
    assert "dummy_finish: completed" in out


def test_cli_run_single_stage(env_dir, capsys):
    assert cli.main(["new", "Demo"]) == 0
    project_id = re.search(r"p_[0-9a-f]{10}", capsys.readouterr().out).group(0)
    assert cli.main(["run", project_id, "--stage", "dummy_collect"]) == 0
    assert "dummy_collect: completed" in capsys.readouterr().out


def test_cli_unknown_project_fails(env_dir, capsys):
    assert cli.main(["status", "p_missing"]) == 1
    assert "unknown project" in capsys.readouterr().err
