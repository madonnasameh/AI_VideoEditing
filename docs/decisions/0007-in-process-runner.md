# In-process stage runner, no task queue yet

- Date: 2026-11-25
- Status: Accepted

## Decision

Run stages in the API process. Record runs in SQLite and recover interrupted rows at the
start of a pipeline run.

## Why

The runner is small enough to reason about directly, and the completion gate needs reliable
resume rather than distributed scheduling. A queue can be added later if measurements show
a need.

