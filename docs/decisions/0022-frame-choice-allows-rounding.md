# Frame choice allows 1 ms of rounding

- Date: 2026-12-28
- Status: Accepted

## Decision

The picture at an output time is the last source frame that starts at or before the mapped source time plus
1 ms (`RenderConfig.frame_rounding_ms`). This refines decisions 0016 and 0017, which had no allowance.

Only the choice of picture changes. Clip lengths, audio and the time map stay the same.

## Why

Two roundings, each up to 0.5 ms, can make a frame look later than it is:

- Matroska stores times in whole ms. A frame due at 5066.67 ms is stored as 5067 ms. Without the allowance,
  the renderer repeated the frame before it and dropped this one, for up to every third frame at 30 fps.
- Edit plans use whole ms. A cut at a frame that starts at 3336.67 ms can be written as 3336 ms, and would
  then show the previous frame first, which can be the previous slide.

## Alternatives considered

- The nearest frame. Rejected: a cut could show a frame that starts up to half a frame too early or late, and
  a variable source could show a slide before its time.
- Correct Matroska times to an exact grid. Rejected: it needs a rate that the file may state wrongly, and does
  not help with cut times.

## Protected by

`tests/render/test_render.py`
