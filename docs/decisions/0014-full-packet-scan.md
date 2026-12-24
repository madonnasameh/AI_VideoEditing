# Probe reports measure every packet

- Date: 2026-12-24
- Status: Accepted

## Decision

Probing reads the timestamps of every packet once, without decoding. The result is stored as an
optional `packet_scan` on each video and audio stream: packet count, first and last time, and the
largest step between packets. Video also gets keyframe positions and a VFR result for the whole
file.

- `is_vfr` follows the full scan when there is one.
- Matroska stores the end time as a stream's duration. `duration_ms` is corrected to end minus
  start, and `duration_source` says `PACKET_SCAN`.
- More than 500 ms of missing audio in one place gives an `AUDIO_DROPOUT` warning. Decision 0013
  keeps the times right, but the missing speech cannot be recovered.
- If the scan fails, `packet_scan` is null and the report carries `PACKET_SCAN_UNAVAILABLE`.
- `probe_report` goes from version 3 to 4 and `media_metadata` from 1 to 2. Readers accept both
  the old and the new version. Writers always write the new one. `source_map` is unchanged.

## Why

The first 256 packets missed frame rate changes later in a lecture, keyframes were not recorded,
and Matroska durations were wrong when a stream did not start at 0. The renderer needs all three.

A scan of a 60-minute, 3.4 GB file took 4.5 s (MP4) and 6 s (Matroska) with FFmpeg 9.1 on
Windows, against 0.4 s for the old probe.

## Alternatives considered

- Scan only when a renderer asks. Rejected: wrong durations and late VFR would stay in every
  report.
- A separate artifact for the scan. Rejected: it adds a file and a schema for facts that describe
  the same streams.
- Accept only version 4. Rejected: existing files would become unreadable instead of being
  rebuilt when next used.
- Use packet durations to find dropouts. Rejected: MP4 stretches the packet before a dropout to
  cover it.

## Protected by

`tests/media/test_packet_scan.py`
