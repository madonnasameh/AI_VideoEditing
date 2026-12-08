# The edit plan is the source of truth

- Date: 2026-12-08
- Status: Accepted

## Decision

The edit plan (EDL) describes the intended edit. The rendered video is derived from it.
The `render` stage therefore takes only `edit_plan` as input, never the probe report,
transcript or knowledge graph directly.

## Why

If the renderer read earlier artifacts directly, the same edit could produce different
videos depending on which artifacts it happened to consult. Keeping one source of truth
makes renders reproducible and reviewable: approve the plan, and the video follows.

## Alternatives considered

Letting `render` read the transcript and knowledge graph as well. Rejected: it would
duplicate planning logic in the renderer and break the rule above.

## Protected by

`tests/test_manifest.py`
