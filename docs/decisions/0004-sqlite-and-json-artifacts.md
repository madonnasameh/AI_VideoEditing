# SQLite runs, JSON artifacts, atomic writes

- Date: 2026-11-25
- Status: Accepted

## Decision

Store run and approval records in SQLite through the standard library. Store artifact bodies
as JSON files with a hash in their metadata. Write to a temporary file and replace it
atomically.

## Why

SQLite is already installed with Python and is enough for one local application. Separate
JSON files are easy to inspect and move. Atomic replacement prevents partial artifacts.
