"""Where a render may write (decision 0026)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from backend.services.render.errors import UnsafeOutputPath
from backend.services.render.paths import require_safe_output


@pytest.fixture
def source(tmp_path: Path) -> Path:
    path = tmp_path / "original" / "source.mp4"
    path.parent.mkdir()
    path.write_bytes(b"original")
    return path


@pytest.fixture
def root(tmp_path: Path) -> Path:
    path = tmp_path / "renders"
    path.mkdir()
    return path


def link(path: Path, target: Path, *, folder: bool = False) -> None:
    try:
        path.symlink_to(target, target_is_directory=folder)
    except OSError:
        pytest.skip("this Windows account may not create symbolic links")


def test_a_path_inside_the_root_is_returned_without_dots(source: Path, root: Path):
    (root / "a").mkdir()
    found = require_safe_output(root / "a" / ".." / "cut.mp4", source, root)
    assert found == root.resolve() / "cut.mp4"


def test_relative_paths(source: Path, root: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.chdir(root)
    assert require_safe_output(Path("cut.mp4"), source, Path(".")) == root.resolve() / "cut.mp4"
    with pytest.raises(UnsafeOutputPath, match="source video"):
        require_safe_output(Path("../original/source.mp4"), source, Path(".."))


@pytest.mark.parametrize("name", ["../cut.mp4", "../renders-2/cut.mp4", "a/../../cut.mp4", "."])
def test_outside_the_root(source: Path, root: Path, name: str):
    with pytest.raises(UnsafeOutputPath, match="not inside"):
        require_safe_output(root / name, source, root)


def test_a_linked_folder_that_leads_outside(source: Path, root: Path, tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    link(root / "door", outside, folder=True)
    with pytest.raises(UnsafeOutputPath, match="not inside"):
        require_safe_output(root / "door" / "cut.mp4", source, root)


def test_links_to_the_source(source: Path, root: Path):
    link(root / "soft.mp4", source)
    with pytest.raises(UnsafeOutputPath, match="source video"):
        require_safe_output(root / "soft.mp4", source, root)


def test_hard_link_to_the_source(source: Path, root: Path):
    os.link(source, root / "hard.mp4")
    with pytest.raises(UnsafeOutputPath, match="source video"):
        require_safe_output(root / "hard.mp4", source, root)


def test_a_link_to_nothing(source: Path, root: Path):
    link(root / "cut.mp4", root / "later.mp4")
    with pytest.raises(UnsafeOutputPath, match="is a link"):
        require_safe_output(root / "cut.mp4", source, root)


@pytest.mark.skipif(os.name != "nt", reason="only Windows ignores upper and lower case")
def test_other_spelling_of_the_source_on_windows(source: Path, tmp_path: Path):
    with pytest.raises(UnsafeOutputPath, match="source video"):
        require_safe_output(Path(str(source).upper()), source, tmp_path)


def test_missing_root(source: Path, tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        require_safe_output(tmp_path / "no" / "cut.mp4", source, tmp_path / "no")
