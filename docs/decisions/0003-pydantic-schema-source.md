# Pydantic models are the schema source

- Date: 2026-11-25
- Status: Accepted

## Decision

Define artifact shapes as Pydantic v2 models. Export JSON Schema files from those models.
The exported files are generated, not hand-written.

## Why

One definition keeps validation and documentation in step. Regeneration is a script, so a
schema file cannot drift away from the model without a test failing.

## Alternatives considered


