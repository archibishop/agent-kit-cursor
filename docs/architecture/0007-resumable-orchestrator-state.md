# ADR 0007: Resumable orchestrator state

## Context

The pipeline calls a model at four steps and does everything else in process.
A run can stop after planning, after a failed precheck, or after GitHub
rejects a push. Starting over would re-plan issues that already have tasks
and could open a second PR.

## Decision

The orchestrator is a script, [`orchestrator/run.py`](../../orchestrator/run.py),
not an agent. Issues and tasks live in `.agent-kit/state.json`. Saves are
atomic. Each command (`plan`, `code`, `check`, `qa`, `pr`, `all`) loads that
file and continues from the current status. Intake will not insert an issue
that is already present. Eligible work is only `planned` or `rework`, and
only when the plan is not still `architect: required`. A PR that fails to
push or to open stays `verified` so the next `pr` retries it. Once the PR is
open, the issue label changes from `agent-ready` to `agent-pr-open`, which
removes it from later intakes.

GitHub access goes through the `gh` CLI in [`orchestrator/forge.py`](../../orchestrator/forge.py),
with the runner injectable so tests do not need a network.

## Consequences

Any step can be rerun. A crash after a successful model call is recovered
from the status field, not from the transcript. Two processes writing
`state.json` are serialized by a lock inside one process, not across
processes. The daily workflow sets `cancel-in-progress: false` so a second
scheduled run does not kill the first. Status values are the contract: tools
that edit `state.json` by hand can strand a task if they invent a status the
loop does not read.

## Status

Accepted
