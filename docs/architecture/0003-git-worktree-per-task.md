# ADR 0003: One git worktree per task

## Context

A wave can implement several tasks at once. They must not share a working
tree or a branch. Overlapping edits would make the per-task diff meaningless.

## Decision

[`scripts/worktree.py`](../../scripts/worktree.py) creates a worktree for the
task branch, from the base ref when the branch is new. The default path is a
sibling directory, `<repo>-worktrees/<branch-slug>`. The coder runs in that
directory. [`orchestrator/run.py`](../../orchestrator/run.py) selects a wave
with `select_wave`: at most `wave_size` tasks whose file specs do not overlap,
and codes them in a thread pool. After a successful PR the worktree is removed
when `cleanup_worktrees` is true.

A cloud coder pushes its own branch. The orchestrator fetches that branch into
the worktree (fast-forward if one already exists) and then runs the same
precheck and verifier.

## Consequences

Parallel tasks stay isolated, and a failed task can be retried in the same
worktree. Waves are only as wide as the non-overlapping set, so a pile of
tasks that all touch the same file runs one at a time. Worktrees live outside
the clone and are git-ignored via `*-worktrees/`. The daily PR cap can stop a
later wave even when more non-overlapping tasks are waiting.

## Status

Accepted
