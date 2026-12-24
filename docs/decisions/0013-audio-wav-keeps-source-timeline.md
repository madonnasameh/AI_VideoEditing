# audio.wav keeps the source timeline

- Date: 2026-12-24
- Status: Accepted

## Decision

`audio.wav` is written by timestamp. Time that is missing from the source audio becomes
silence, and overlapping audio is trimmed, using the FFmpeg filter
`aresample=async=1:min_hard_comp=0.01`. The rule `source_ms = wav_ms + audio_offset_ms`
therefore holds for the whole file. The proxy's audio track uses the same filter.

After extraction, the end of the WAV on the source timeline is compared with the end of the
last audio packet in the source. If they differ by more than `audio_end_tolerance_ms`
(default 50), the artifacts carry an `AUDIO_TIMELINE_MISMATCH` warning. If the end cannot be
measured, they carry `AUDIO_TIMELINE_UNVERIFIED`. Neither stops processing.

## Why

Without the filter, samples are written back to back, so a dropout makes everything after it
early. The 1% duration tolerance hid this: it allows 36 s in a one-hour lecture. Word times
and cut points depend on this mapping.

In the proxy, a dropout left a hole in the audio timestamps, which only some decoders respect.
Overlapping audio could not be encoded at all, so the lecture was rejected.

Worst error between an audio click and a video flash, in 5-minute MP4/AAC clips, FFmpeg 9.1
on Windows:

| Dropouts | No filter | `async=1` | With `min_hard_comp=0.01` |
|---|---|---|---|
| None | 0.1 ms | 0.1 ms | 0.1 ms, same bytes |
| One of 2 s | 2000 ms | 0.1 ms | 0.1 ms |
| 20, 100 and 500 ms | 620 ms | 20 ms | 0.1 ms |
| 20 of 20 ms | 400 ms | 80 ms | 0.1 ms |

The limit is 50 ms because sound files differed by up to 21 ms, and files with the shifts
above by 160 ms or more. It can miss one shift under 50 ms, or a dropout cancelled by an
overlap.

## Alternatives considered

- `aresample=async=1` alone. Rejected: it ignores errors below 100 ms, which add up.
- `first_pts=0`. Rejected: the offset would have to become the container start time, and it
  does not fix short dropouts.
- `async=1000`. Equally accurate in the tests. Rejected: it may stretch audio.
- Compare container durations. Rejected: containers disagree on what they mean, and a dropout
  as long as a late audio start goes unnoticed.
- Store a list of offsets, one per dropout. Rejected: it changes the source map schema and
  every consumer would have to apply it.
- Fail when the ends differ. Rejected: a small timing problem would block a whole lecture.

## Protected by

`tests/media/test_derive.py` and `tests/media/test_derive_plan.py`
