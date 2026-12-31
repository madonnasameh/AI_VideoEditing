# Low frame rates are multiplied, so that cuts stay accurate

- Date: 2026-12-31
- Status: Accepted

## Decision

This replaces decision 0020 for constant sources below 20 fps. The rest of 0020 still holds.

- A source below 20 fps is rendered at the smallest whole multiple of its rate that reaches 20 fps. 1, 5 and
  10 fps become 20, and 15 becomes 30. The limit is `RenderConfig.min_frame_rate`.
- A clip that gets no frame is refused with `CLIP_WITHOUT_FRAME`. All such clips are reported together.
- A render is refused with `LENGTH_NOT_KEPT` if rounding to frames changes the approved length by more than
  50 ms (`RenderConfig.length_tolerance_ms`). With the default rates this cannot happen.

## Why

Cuts are rounded to whole output frames, and the audio is cut at the same place. In a 1 fps recording of slides
a frame lasts a second. A plan of 1400 ms was rendered as 1000 ms, so 400 ms of approved speech was missing and
nothing reported it: the checks after a render compare the file with the rounded length. A plan of three 500 ms
clips passed every check and then failed with an error about the time map.

At 20 fps rounding changes the length by at most 25 ms. The picture does not change, because each source frame
is only repeated. 23.976 and 24 fps are not touched.

## Alternatives considered

- Always at least 30 fps. Rejected: 24 and 25 fps have no multiple near it, and would become 48 and 50.
- A fixed 30 fps for low rates. Rejected: frames would be repeated unevenly.
- Cut the audio exactly and only round the picture. Rejected: the two would drift apart, or need silence.
- Only refuse such plans. Rejected: recordings of slides are a normal source.

## Protected by

`tests/render/test_qa_scenarios.py` and `tests/render/test_command.py`
