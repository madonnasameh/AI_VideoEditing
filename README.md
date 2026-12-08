# ReFrame

Shortens lecture videos while keeping the important concepts, in Arabic and English.
The backend analyzes speech, slides and educational structure, then writes an edit
decision list that a renderer turns into a shorter video.

## Status

Phase 0 is done: schemas, pipeline manifest, artifact storage, stage runner, API and CLI.
Phase 1 adds the evaluation dataset and metrics. Media processing stages come later.
The roadmap is in `docs/research/implementation-roadmap.md`.

## Setup

Python 3.11 or newer is required. Work in a virtual environment.

With make:

    make setup

Without make:

    python -m venv .venv
    python -m pip install -e ".[dev]"

On Windows use `.venv\Scripts\python.exe` instead of `python` once the venv exists.

## Tests and checks

    make check
    make test
    make lint
    make format

Plain equivalents:

    python -m pytest
    python -m ruff check .
    python -m ruff format --check .
    python -m ruff format .
    python -m ruff check --fix .

## Regenerating schemas

    make schemas
    python scripts/export_schemas.py

## Running the dummy pipeline

    make demo

Or step by step:

    python -m backend.cli new "Demo lecture" --pipeline dummy
    python -m backend.cli run <project_id>
    python -m backend.cli approve <project_id> dummy_draft --by <your name>
    python -m backend.cli run <project_id>
    python -m backend.cli status <project_id>

The first run stops at the approval gate. The second finishes the pipeline.

## Who works on what

Person A: repo structure, pipeline manifest, artifact store, stage runner, approvals, dummy stages, API and CLI.
Person B: artifact schemas and models, datasets and annotation, evaluation harness and metrics. Decision records are in `docs/decisions/`.

## Layout

| Path | Purpose |
|---|---|
| `backend/core/` | Time, text, schemas, storage, manifest and cache |
| `backend/workers/` | Stage registry, runner and dummy stages |
| `backend/services/` | Projects and approvals |
| `backend/database/` | SQLite schema and helpers |
| `backend/api/`, `backend/cli.py` | HTTP and command-line entry points |
| `pipeline_defs/` | Pipeline manifests |
| `schemas/artifacts/` | Exported JSON Schemas |
| `projects/` | Runtime data, ignored by git |
| `evaluation/` | Datasets, annotations and results |
| `docs/` | Architecture, decisions and research notes |
