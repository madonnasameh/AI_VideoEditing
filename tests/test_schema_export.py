import json
from pathlib import Path

from scripts.export_schemas import export_schemas

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_committed_artifact_schemas_match_pydantic_models(tmp_path):

    out = tmp_path / "schemas" / "artifacts"
    out.mkdir(parents=True)
    written = export_schemas(tmp_path)

    committed_dir = REPO_ROOT / "schemas" / "artifacts"
    committed = {p.name for p in committed_dir.glob("*.schema.json")}
    generated = {p.name for p in written}
    assert generated == committed

    for path in written:
        assert json.loads(path.read_text(encoding="utf-8")) == json.loads(
            (committed_dir / path.name).read_text(encoding="utf-8")
        ), path.name
