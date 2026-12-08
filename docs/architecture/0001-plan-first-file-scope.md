# ADR 0001: Plan-first with a file-scope contract

## Context

Several roles touch one issue: a planner, sometimes an architect, a coder, and
a verifier. They need a handoff that says what "done" is and which files may
change. A model that explores the repo and edits whatever it finds is hard to
check, and hard to run beside another task.

## Decision

Every task starts as a plan file, [`templates/plan.md`](../../templates/plan.md),
parsed by [`scripts/plan.py`](../../scripts/plan.py). The planner writes one
file per task under `docs/plans/`, about 300 lines and one concern, with
acceptance criteria that name tests, a test command, a manual test, and a
`## Files to change` list. `architect` is `none`, `required`, or `done`.

[`scripts/precheck.py`](../../scripts/precheck.py) rejects a diff that touches
anything outside that list (exact path, glob, or directory prefix). The coder
prompt and `rules/core.mdc` say the same thing. The orchestrator will not
create a task from a plan that is missing those sections.

## Consequences

The plan file is the source of truth for scope, tests, and the manual test
plan that later lands in the PR body. Tasks stay small enough to review.
A plan that is wrong constrains the coder to the wrong files until someone
edits the plan. The architect runs only when the plan asks for it, and the
note is appended to that same file.

## Status

Accepted
