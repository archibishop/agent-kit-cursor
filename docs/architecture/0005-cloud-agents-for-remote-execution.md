# ADR 0005: Cloud agents for remote execution

## Context

Local roles need an agent CLI on the machine (`grok` or `cursor-agent`). A
scheduled run on GitHub Actions has no such CLI. The same pipeline should be
able to run a role either place, and a coder that already ran in the cloud
should be able to continue when precheck or the verifier fails.

## Decision

`modes` in [`orchestrator/config.py`](../../orchestrator/config.py) sets each
of planner, architect, coder, and verifier to `local` or `cloud`.
[`orchestrator/agents.py`](../../orchestrator/agents.py) dispatches.
[`orchestrator/cloud.py`](../../orchestrator/cloud.py) talks to the Cursor
Cloud Agents API v1: create a run, poll until a terminal status, read token
usage, and send a follow-up to the same agent id. `autoCreatePR` is false.
The orchestrator still fetches the branch, prechecks it, verifies it, and
opens the PR.

`--cloud` flips every role. The installed workflow
[`templates/workflows/agent-kit-daily.yml`](../../templates/workflows/agent-kit-daily.yml)
runs `run.py --cloud all` on weekday mornings. Prompts for the planner and
the verifier carry the issue, the plan, and the diff, so those roles do not
need the Actions checkout as their workspace. A cloud planner may return plan
files as `<<<PLAN` blocks, which the orchestrator writes under `docs/plans/`.

## Consequences

CI can run the loop with an API key and `gh`, and no local agent binary.
Reworks keep the cloud agent's conversation via follow-up. The orchestrator
depends on the cloud agent pushing a branch. A finished run that pushed no
branch, and does not already have a worktree, fails the code step. Usage tokens are whatever the usage endpoint
returns. Local runs stay available for a laptop, with estimated token counts.

## Status

Accepted
