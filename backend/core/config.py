import os
from pathlib import Path


def data_dir() -> Path:
    value = os.environ.get("LECTURE_EDITOR_DATA_DIR", "").strip()
    if value:
        return Path(value).expanduser()
    return Path("projects")


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]
