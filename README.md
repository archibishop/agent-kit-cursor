# agent-kit-cursor

A versioned kit of Cursor agents, skills, rules, and scripts that turns labelled
GitHub issues into reviewed, tested pull requests at low token cost, with
quality tracked next to volume.

This repo implements **Phase 1** of the implementation guide: plan file
template, core agents and skills, rules, pre-check and worktree scripts, and an
installer. The context store (`ctx.py`), full orchestrator, and cloud/scheduled
runs (Phases 2 and 3) are not built yet.

## Principles

- Scripts do the deterministic work; models do the judgment.
- The plan file is the handoff between agents.
- Look up, do not explore.
- Right-sized agents; skills before subagents.
- Versioned and portable: improve the kit once, reuse it everywhere.
- Tested twice: unit tests plus a manual test plan.
- Quality next to volume: track reverts, post-merge bugs, and review time.

## Layout

```
agents/       Cursor subagents: planner, architect, verifier, explorer
skills/       implement-task, qa-review, create-pr, testing-standards,
              architecture-review, task-breakdown, daily-brief
rules/        core.mdc (always on), pr-workflow.mdc
scripts/      precheck.py, worktree.py, install.py (+ plan.py parser)
templates/    plan.md, pr-body.md, AGENTS.md.template
docs/         architecture notes
tests/        unit tests for the scripts
```

## Use it in a project

```bash
python3 scripts/install.py /path/to/your/project --project your-project
```

This copies agents, skills, and rules into the project's `.cursor/`, adds a
thin `AGENTS.md` (edit the commands in it), and creates `docs/plans/`. Existing
files are skipped unless you pass `--force`. Then open the project in Cursor
and confirm the agents and skills appear, and smoke-test by asking the
`planner` agent to plan a small issue.

## Daily loop

1. Label issues `agent-ready`.
2. Ask `planner` for plan files in `docs/plans/` (copy `templates/plan.md`).
3. For each non-overlapping plan, create a worktree and run the
   `implement-task` skill in it:
   ```bash
   python3 scripts/worktree.py create agent/42-2-tax-rounding --base main
   ```
4. Run the pre-checks from inside the worktree. Nothing reaches QA unless they pass:
   ```bash
   python3 /path/to/agent-kit-cursor/scripts/precheck.py docs/plans/42-2.md --base main
   ```
   It checks plan completeness, files changed against "Files to change",
   diff size against `max_lines`, a secrets scan, test integrity (no removed
   assertions or added skips), and finally runs the plan's focused test
   command. It prints only failures.
5. Run the `verifier` agent with the plan path and diff.
6. Open the PR with the `create-pr` skill, starting from `templates/pr-body.md`.
7. End of day: run the `daily-brief` skill.

Clean up with `python3 scripts/worktree.py remove <path>`.

## Definition of done

Plan file exists and was followed; unit tests cover the change; manual test
plan present; focused tests pass; pre-checks pass; verifier returns PASS; the
PR description includes the manual test plan.

## Development

Python 3.9+, standard library only.

```bash
python3 -m unittest discover -s tests -v
```
