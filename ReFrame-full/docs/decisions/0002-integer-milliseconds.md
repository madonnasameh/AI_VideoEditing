# Integer milliseconds with source PTS and timebase

- Date: 2026-11-25
- Status: Accepted

## Decision

Use integer `start_ms`, `end_ms` and `duration_ms` for application time. Keep the original
PTS values and stream timebase beside them. Reject floats in time ranges.

## Why

Integers avoid rounding drift when comparing intervals. Milliseconds alone cannot describe
variable-frame-rate media, so the source timing stays available for rendering and QA.

