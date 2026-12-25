# Frames hidden by the container are not expected in the proxy

- Date: 2026-12-24
- Status: Accepted

## Decision

`packet_scan` counts the packets that the container marks as discarded, in `discarded_packets`.
The proxy must have `nb_frames - discarded_packets` frames, and hidden frames are left out when
its frame times are compared with the source.

This extends decision 0014 within `probe_report` version 4, which had not been released yet.

## Why

An MP4 can contain frames that its edit list tells players not to show. FFmpeg does not decode
them, but the stored frame count includes them. A real OBS Studio recording with one hidden last
frame was rejected: its proxy had 21842 frames and the file claimed 21843. MP4 files trimmed
without re-encoding can hide many more.

## Alternatives considered

- Allow a difference of a few frames. Rejected: it would hide frames that are really lost, and
  trimmed files can hide dozens.
- Drop the frame count check. Rejected: it is the check that notices a lost frame.
- Count decoded frames. Rejected: it means decoding the whole source once more.

## Protected by

`tests/media/test_derive.py` and `tests/media/test_packet_scan.py`
