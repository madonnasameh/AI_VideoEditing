# Python for the whole backend, no Rust; measure before optimizing

- Date: 2026-12-08
- Status: Accepted

## Decision

The backend is Python throughout, with no Rust components. Every stage run records its
duration and peak memory. Performance work starts from those measurements, not from
guesses about bottlenecks.

## Why

One language keeps the dummy pipeline and early stages simple to run and debug. If a
stage later proves too slow, its recorded metrics will show whether it is worth
rewriting, and in what.

## Alternatives considered

Writing hot stages in Rust from the start. Rejected: no stage has yet shown a bottleneck
that justifies a second language and its build complexity.

## Protected by

`tests/test_runner.py`
