# Remapped ranges keep their input, and drift is reported by segment

- Date: 2026-12-30
- Status: Accepted

## Decision

This adds to decision 0017 and changes none of its rules.

- `remap_intervals` returns one result for each source range, in the same order, including removed ranges.
- A range is `kept`, `cut` or `removed`. `kept` and `cut` are judged against the edit plan, not against the
  frame-rounded end of the segment. A range with nothing in the output is always `removed`.
- An empty range is an error that gives its position. It is not skipped.
- A rejected render reports the drift of the first and last frame of each segment. The drift is in the
  error, not in the artifact, so `time_map` stays at version 1.
- Frames and audio keep separate tolerances, 1 ms and 40 ms.
- A stored map is read with `load_time_map`, which needs the hash of the video.

The check after a render compares timestamps. It cannot show that a segment holds the right source material:
two plans with equal total length pass each other's check. Tests with numbered frames and beeps prove that
instead.

## Why

Captions need to know which word each piece came from, and which words are gone. At 29.97 fps a word that ends
at a cut can lose some ms to frame rounding, although the plan keeps it.

One tolerance of 40 ms would accept a frame that is one frame late, which is 33 ms at 30 fps.

## Alternatives considered

- Return a flat list of output pieces. Rejected: the link to each word is lost.
- Compare the length of a range before and after. Rejected: rounding would look like a cut.
- Store the drift in the artifact. Rejected: it is almost always 0 for a render that passed, and the largest
  error is stored already.
- Compare pictures or sound with the source after every render. Rejected for now: it decodes the source again,
  and a still slide or silence gives no clear answer.

## Protected by

`tests/render/test_time_map.py` and `tests/render/test_render.py`
