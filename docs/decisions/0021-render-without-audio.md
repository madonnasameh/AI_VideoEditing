# A source without audio renders to a video without audio

- Date: 2026-12-28
- Status: Accepted

## Decision

If the probe report has no selected audio stream, the output has no audio stream either. The audio times in
the time map and the render report are null, and the report has a `NO_AUDIO` warning.

If the source has audio that ends before a clip, that clip is silent and the output keeps its audio stream.

Uploads without audio are still rejected by Phase 2. This decision does not change that.

## Why

The renderer should not depend on a rule of another phase that may change. Null says plainly that there is
no audio. `time_map` stays at version 1, because no `time_map` had been stored before this change.

## Alternatives considered

- Add a silent track. Rejected: the report would show audio that the source never had.
- Refuse to render. Rejected: the cut itself is valid.

## Protected by

`tests/render/test_render.py`
