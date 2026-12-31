# A failed render saves its reason, but not as an artifact

- Date: 2026-12-31
- Status: Accepted

## Decision

When a render fails, `<name>.render_report.json` is written with `status: "failed"` and a structured error:
code, category, message, problems, and the FFmpeg call with its exit code and last stderr lines. The error is
then raised, so the runner marks the run as failed.

- A successful `render_report` (version 3) has `status: "succeeded"` and names its video in `output_file`.
- The two are separate models. Only the successful one is a registered artifact type.
- The next attempt may replace the report of a failure. It may never replace a successful one.
- Nothing is written if the output path itself is refused, or if the render is interrupted with Ctrl+C.

## Why

A failure must be readable by a program after the process has ended. But `qa` reads `render_report`, and the
runner caches what a stage returns. A failure in the artifact store could be cached or taken for a video.

## Alternatives considered

- One model with optional fields. Rejected: every reader would have to check for missing measurements.
- Return the failure as the stage's output. Rejected: the runner would mark the run as completed and cache it.
- Only the error text in `stage_runs`. Rejected: it has no structure, and renders outside the runner lose it.

## Protected by

`tests/render/test_render.py` and `tests/render/test_stage.py`
