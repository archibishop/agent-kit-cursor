# ADR 0006: Cost and quality logging with a daily brief

## Context

A count of merged PRs hides rework, reverts, and review time. Token spend is
easy to lose because local CLIs and the Cloud Agents API report it
differently. The brief has to be reproducible from stored data, not from a
model summarizing the day.

## Decision

[`orchestrator/state.py`](../../orchestrator/state.py) appends one JSON line
per step to `.agent-kit/events.jsonl`: timestamp, task, step, success,
duration, token count, whether the count is estimated, and a short detail.
Local runs estimate tokens from prompt and output length and set the flag.
Cloud runs store `totalUsage.totalTokens` from the API.

[`orchestrator/brief.py`](../../orchestrator/brief.py) is a pure collect step
over state, events, lessons, merged PRs, and `bug` issues, then a Markdown
render. Volume (merged PRs, PRs opened) is printed in the same section as
first-pass rate, revert rate, post-merge bugs, median time to merge, and
median diff size. Cost is total tokens, tokens per opened PR, and tokens by
step. The top recurring failure reasons are listed so a repeated precheck or
verifier failure is visible.

The `daily-brief` skill tells the model to quote that file and not recompute
the figures.

## Consequences

A day can be compared with another day from the files, and the unit tests
cover `collect` without GitHub. Local token numbers are estimates and are
labelled. The brief's view of "agent PRs" is branch prefix plus URLs already
in state, so a renamed branch that was never recorded is absent. Review time
is open-to-merge, which includes time the PR sat waiting, not only active
review.

## Status

Accepted
