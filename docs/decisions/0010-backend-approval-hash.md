# Approval is enforced by the backend, tied to the artifact hash

- Date: 2026-12-08
- Status: Accepted

## Decision

Stages whose output requires approval cannot be consumed downstream until the backend
holds an approval row for the exact artifact hash they would read. Approving in the
frontend alone does not count. If the gated stage is re-run and its output changes, the
old approval no longer matches and the gate blocks again.

## Why

The gate has to hold for every client, not just one web page. Tying approval to the
content hash means an approval can never silently apply to different material than the
one that was reviewed.

## Alternatives considered

A frontend-only approval button, or approvals tied to a stage name without a hash.
Rejected: the first is not a security boundary, and the second would let changed output
reuse an old approval.

## Protected by

`tests/test_approvals.py`
