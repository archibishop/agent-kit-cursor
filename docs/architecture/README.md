# Architecture

How this kit is built. The overview matches the code on `main`. ADRs record
decisions that code already implements.

The architect agent adds a new ADR here, one file per decision
(`000N-short-title.md`), when a plan is marked `architect: required` and the
decision belongs to the kit.

## Overview

- [Overview](overview.md) — components, the path from an `agent-ready` issue to a pull request, context, state, config, and safety rails

## ADRs

- [0001 Plan-first with a file-scope contract](0001-plan-first-file-scope.md)
- [0002 Deterministic precheck before LLM QA](0002-deterministic-precheck.md)
- [0003 One git worktree per task](0003-git-worktree-per-task.md)
- [0004 Local SQLite context store with path-scoped lessons](0004-sqlite-context-store.md)
- [0005 Cloud agents for remote execution](0005-cloud-agents-for-remote-execution.md)
- [0006 Cost and quality logging with a daily brief](0006-cost-and-quality-logging.md)
- [0007 Resumable orchestrator state](0007-resumable-orchestrator-state.md)
