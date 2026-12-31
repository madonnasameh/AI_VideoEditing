# A cached result is used only if it is the latest and its files are intact

- Date: 2026-12-31
- Status: Accepted

## Decision

The runner uses a cached result only if all of these hold:

- A completed run has the same cache key.
- The artifact of that run is still the latest one of the stage.
- The stage's optional `outputs_intact` check passes.

A stage can also register `cache_facts`. It returns values for `cache_key_fields` that are not in the project
config, such as tool versions. `StageContext` now has `data_dir`, so that a stage can find its files.

The first new rule changes the behaviour of the Phase 0 runner. The rest is optional for each stage.

## Why

The runner looked up the run by its key but then returned the latest artifact. After running with settings A,
then B, then A again, it reported a cache hit and returned the result of B. For `render` that is the wrong video.

A cache key field that is missing from the config counts as null, so a changed setting or tool version was not
noticed. And the runner cannot know that a file outside the artifact store was deleted.

## Alternatives considered

- Return the older artifact that matches the key. Rejected: later stages read the latest one, so they would
  still use B.
- Put the facts into the config of each `StageRunner`. Rejected: each caller would have to remember it, and
  forgetting it gives a wrong cache hit without an error.

## Consequences

Going back to earlier settings runs the stage again and counts as a revision.

## Protected by

`tests/test_runner_cache.py`
