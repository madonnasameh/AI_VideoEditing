# Edit plan checks report every error, from one set of rules

- Date: 2026-12-27
- Status: Proposed

## Decision

`validate_edl` returns every problem of an edit plan as a list. Each has a code, a message and, when it is
about one clip, the clip's position counted from 0.

- The rules that need only the plan are written once, in `plan_rules.py`. The `EditPlan` model uses the
  same rules, so an invalid plan still cannot be created from data, stored or approved.
- `EditPlanShape` has the same fields without those rules. It exists only so that an invalid plan can be
  examined. It is never stored or rendered.
- Fields that are missing, have the wrong type or are reserved are reported first, alone.
- If the plan is for another source, its clips are not compared with this video.
- One mistake is reported once: an empty clip is not also reported as too short or overlapping.
- Plans in format version 1 are rejected. They have no `plan_id` or `created_by`.

## Why

A person or a planner fixing a plan should see all of its problems at once. The model alone stopped at the
first broken rule, and any broken rule hid every problem with the source.

Checks that would compare a wrong type, or a different video, could only give false errors.

## Alternatives considered

- A second validator on the raw JSON. Rejected: its rules could drift apart from the model's.
- Remove the rules from the model. Rejected: an invalid plan could then be stored and approved.
- Guess values for broken fields and continue. Rejected: it gives errors that are not real.
- Convert version 1 plans. Rejected: the missing IDs would have to be invented.

## Protected by

`tests/render/test_edit_plan.py` and `tests/render/test_plan_io.py`
