# Edit plan clips are half-open and chronological

- Date: 2026-12-25
- Status: Proposed

## Decision

Every range in an edit plan is half-open, `[start_ms, end_ms)`: `start_ms` is kept and `end_ms` is
not. A clip lasts exactly `end_ms - start_ms`.

- At any time inside a clip, the picture is the last source frame at or before that time. A clip that
  starts on a still slide therefore shows the slide from its first moment.
- Two clips touch when one ends where the next starts. This is allowed, and there is no cut between
  them, so a fade there is an error.
- A clip may end exactly where the selected video stream ends, but not 1 ms later.

The order of the `clips` list is the output order. The list must also be chronological, and clips
must not overlap. The model checks both, so a plan that breaks them cannot be stored or approved.

## Why

With half-open ranges, lengths add up without corrections, each instant belongs to at most one clip,
and splitting a clip in two changes nothing.

Chronological order protects what the project promises: a prerequisite is never moved after the
material that needs it. Without overlaps, each source time appears at most once in the output, so the
time map gives one answer in both directions. Captions, chapters and QA depend on that.

## Alternatives considered

- Closed ranges, `[start_ms, end_ms]`. Rejected: lengths need a + 1, and touching clips either share
  an instant or leave a gap.
- A start and a duration. Rejected: comparing two clips needs a sum each time, and the other artifacts
  store a start and an end.
- Any order. Rejected for now: no planned feature needs it, and it could break prerequisite order.
- Sort the clips on load. Rejected: the video would differ from the plan that was approved.
- A separate `output_order` number. Rejected: it could disagree with the list order.

If reordering is needed later, list order already expresses it. The chronological rule would be
relaxed in a new schema version, with a new decision.

## Protected by

`tests/render/test_edit_plan.py`
