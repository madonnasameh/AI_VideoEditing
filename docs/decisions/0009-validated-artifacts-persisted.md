# Every stage writes a validated artifact

- Date: 2026-12-08
- Status: Accepted

## Decision

Every stage writes its output as a persisted, validated artifact before it is marked
complete. Later stages read those persisted artifacts from the artifact store, never
in-memory results passed between stages.

## Why

Persisted artifacts make the pipeline inspectable, resumable after a crash, and safe to
re-run: a stage can only consume data that passed schema and hash checks on disk.

## Alternatives considered

Passing stage results in memory and writing files only at the end. Rejected: a crash
would lose completed work, and downstream stages could not validate what they read.

## Protected by

`tests/test_runner.py`
