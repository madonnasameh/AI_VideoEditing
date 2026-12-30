# Render with one FFmpeg call that re-encodes

- Date: 2026-12-28
- Status: Accepted

## Decision

A plan is rendered by one FFmpeg call. It reads the original, cuts each run of touching clips with
`trim` and `atrim`, joins them with `concat`, and re-encodes. Stream copy is not used for Gate 1.

Stream copy may be added later as an optimisation, for plans where every run starts on a keyframe. It
needs its own decision, because it would keep a variable frame rate and break decision 0017.

## Why

The output must match the planned time map (decision 0017), which allows 1 ms of frame time error.

Measured on synthetic videos with FFmpeg 9.0.2 on Linux, with 3 and 30 clips, constant and variable
frame rate, and a source that starts at 3 s:

| | Wrong pictures | Worst frame time error | Worst audio error |
|---|---|---|---|
| One call | 0 | 0.0 ms | under 1 ms |
| Temporary files with PCM audio, then joined | 0 | 5.0 ms | 4.8 ms |
| Temporary files with AAC audio, then joined | many, after one extra frame | 21 ms | 40 ms with 3 clips |

A synthetic 5-minute 1080p lecture, cut to 125 s, took 20 to 25 s with one call and 19 to 27 s with
temporary files, for 4 to 40 clips.

## Alternatives considered

- Encode each clip to a temporary file, then join them. Rejected: the joins add timing errors, and it was
  not faster. It uses less memory and could retry one clip, so it may suit plans with hundreds of clips.
- Stream copy when cuts are on keyframes. Rejected for now: keyframes are often seconds apart, so few cuts
  qualify, and it needs a second render path.
- One call that opens the source once for each clip and seeks to it. Rejected: it saved about 10% with 4
  clips and nothing with 20 or 40, and used 1.4 GB of memory instead of 0.6 GB with 40.

## Protected by

`tests/render/test_render.py` and `tests/render/test_command.py`
