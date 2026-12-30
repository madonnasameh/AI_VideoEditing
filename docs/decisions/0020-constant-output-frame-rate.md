# The output frame rate is the source's, or 30 fps when it varies

- Date: 2026-12-28
- Status: Accepted

## Decision

Every render has a constant frame rate, as decision 0017 requires.

- A constant source keeps its own rate, such as 30000/1001.
- Above 60 fps, the rate is divided by a whole number: 120 becomes 60, and 100 becomes 50.
- A variable or unknown rate becomes 30 fps, and the render report has a warning.

The stated base rate is used, not the average. It is halved only if the measured step between frames shows
that the file states twice the real rate, as interlaced H.264 can. The limits are in `RenderConfig`.

## Why

Keeping the source rate avoids repeated or dropped frames. Whole divisors keep motion even. 30 fps is enough
for slides and a speaker, and most screen recordings with a variable rate do not exceed it.

The average is not usable. A last slide that is held for some seconds lowers it, and a test showed a 30 fps
source rendered at 20 fps.

## Alternatives considered

- Always 30 fps. Rejected: it would drop or repeat frames of 25, 24 and 60 fps sources.
- Use the average rate of a variable source. Rejected: it gives odd rates that change with the content.
- Keep the variable rate. Rejected: the time map counts frames of a constant length.

## Protected by

`tests/render/test_command.py` and `tests/render/test_render.py`
