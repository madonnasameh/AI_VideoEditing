# Each render has a folder named after its inputs

- Date: 2026-12-31
- Status: Accepted

## Decision

The `render` stage writes only inside `projects/<project_id>/renders/`. Each render has a folder there, named
with a hash of the edit plan, source, probe report, settings, tool versions and stage version.

- A finished render in that folder is used again if the hash of its video still matches. Anything else there is
  a failed or damaged render, and is cleared before a new one.
- Temporary files are inside that folder. After a killed render, the next one removes them.
- One render runs at a time in a project. A second one is refused, not queued.
- An output path that is the source, a link, or outside the output folder is refused.
- One deadline, the stage's timeout, covers hashing, rendering and checking.
- The edit plan stays the only pipeline input, as decision 0008 requires. The hash of the probe report is in the
  cache key.
- Every render setting is in the cache key except tool paths, timeouts and the length of the error text. A
  project config cannot set the tool paths, because it can be sent over HTTP and would choose what is executed.

The timeout of the stage is 21600 s, as for `derive_media`. A 105 s render that read 150 s of 1080p60 video took
149 s on a laptop. At that speed, cutting 90 minutes to 40 takes about 4600 s, which is over the old 3600 s.
`max_revisions` is 3, as for `planning`, so that each approved plan can be rendered.

## Why

The video is published before the runner stores the artifacts. If the process ends in between, a fixed name lets
the next run find the finished video. It also keeps the earlier video when a new plan is rendered.

## Alternatives considered

- A random name for each attempt. Rejected: a crash leaves videos that nothing refers to.
- Always render again. Rejected: it would delete a good video before the new one is known to be good.
- Add `probe_report` to the inputs. Rejected: it breaks decision 0008.
- Stop processes with `psutil`. Rejected: a new dependency. `taskkill` and process groups are enough.

## Protected by

`tests/render/test_stage.py`, `tests/render/test_paths.py` and `tests/render/test_ffmpeg.py`
