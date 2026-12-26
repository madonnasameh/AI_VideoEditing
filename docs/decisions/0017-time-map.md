# The time map is planned, then checked against the rendered file

- Date: 2026-12-26
- Status: Proposed

## Decision

A new artifact, `time_map`, is the only place that converts between source time and output time.

- It is a list of segments, one for each run of touching clips. Inside a segment, source time minus
  output time is constant.
- It is calculated from the edit plan and the output frame rate, before rendering. The renderer uses
  its frame numbers.
- Output boundaries are the cumulative planned length, rounded half-up to a frame. Milliseconds and
  audio samples are calculated from that frame number.
- After rendering, the timestamps of the real file are compared with the map. If they differ by more
  than the tolerance, the render is rejected. The map is never changed to fit the file.
- A source time is in the output only if it is before the planned end of its clip, even when the last
  frame runs past that end.
- At any output time, the picture is the last source frame at or before the mapped source time.

## Why

Captions, chapters, transcript sync, QA and evaluation need the same answer. With a constant offset
in each segment, converting a kept time there and back is exact.

The rendered file alone cannot give the map, because its frames do not say which source time they came
from. The plan alone cannot show that FFmpeg did what was asked. Using both covers each gap.

## Alternatives considered

- Store the source time of every frame. Rejected: it is large, and audio and captions fall between
  frames.
- Store only the removed ranges, or only the plan. Rejected: every reader would repeat the frame
  rounding.
- Build the map from the rendered file. Rejected: it could describe a wrong render as correct.
- Round each clip separately. Rejected: the errors add up over many clips.

## Protected by

`tests/render/test_timing.py` and `tests/render/test_time_map.py`
