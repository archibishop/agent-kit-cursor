# ADR 0002: Deterministic precheck before LLM QA

## Context

The verifier is a model. Asking it to notice an oversized diff, a secret, a
deleted assertion, or a failing unit test spends tokens on checks a script can
answer the same way every time. Those failures should also come back to the
coder as concrete text.

## Decision

[`scripts/precheck.py`](../../scripts/precheck.py) runs after the coder and
before the verifier. Exit 0 is required. It checks plan completeness, file
scope, `max_lines`, a secret scan of added lines, test integrity (no removed
assertions, no new skip or exclusive-run markers), and the plan's test
command. It prints failures and exits 1, or prints `Pre-checks passed`.

[`orchestrator/run.py`](../../orchestrator/run.py) records the result and, on
failure, feeds the output to the next coder attempt. The verifier prompt then
contains only the plan and the diff, and it must end with `VERDICT: PASS` or
`VERDICT: FAIL`.

## Consequences

QA tokens are spent on judgment: acceptance criteria, edge cases, scope creep,
security. Mechanical failures never reach the verifier. The secret and
test-integrity rules are pattern checks, so a novel secret shape or a weakened
test that still contains the word `assert` can pass. `--skip-tests` exists for
manual callers; the pipeline does not use it.

## Status

Accepted
