# Local mode

Local mode runs this kit against a checkout of any other repository. The
orchestrator stays in the kit clone. It does not install agents, skills, rules,
or `agent-kit.json` into the target, and it does not commit any of those files
onto a task branch.

```bash
# NestJS app whose default branch is develop
~/agent-kit-cursor/scripts/agent-kit-local \
  --project ~/code/omukozi-backend --base-branch develop all

# Django app
~/agent-kit-cursor/scripts/agent-kit-local \
  --project ~/code/omukozi-django --base-branch main plan

# Same flags, without the wrapper
python3 ~/agent-kit-cursor/orchestrator/run.py \
  --local --project ~/code/omukozi-backend --base-branch develop status

# Daily brief, written next to the external state
python3 ~/agent-kit-cursor/orchestrator/brief.py \
  --local --project ~/code/omukozi-django --stdout
```

`scripts/agent-kit-local` is a thin wrapper: it inserts `--local` and execs
`orchestrator/run.py`. Any run.py command (`all`, `plan`, `code`, `status`, …)
works the same way.

## Precedence

Lowest to highest:

1. Built-in defaults in `orchestrator/config.py`.
2. `<project>/agent-kit.json`, when that file already exists. Local mode does not create it.
3. `--config FILE`, a JSON file that can live anywhere (including inside the kit clone).
4. CLI flags: `--base-branch`, `--local`, `--cloud`, `--coder-mode`.

`local_mode: true` in either JSON file turns local mode on without `--local`.
`--local` forces it on. `--base-branch develop` overrides every file.

`AGENT_KIT_HOME` replaces `~/.agent-kit` as the root for external state. The
directory for one repo is `$AGENT_KIT_HOME/<slug>/`. The slug comes from
`origin` (`git@github.com:acme/omukozi-backend.git` and
`https://github.com/acme/omukozi-backend.git` both become `acme-omukozi-backend`).
With no origin, the slug is the folder name.

## Where files live

External store (example slug `acme-omukozi-backend`):

| Path | Contents |
| --- | --- |
| `~/.agent-kit/acme-omukozi-backend/state.json` | Orchestrator issues and tasks |
| `~/.agent-kit/acme-omukozi-backend/events.jsonl` | Step timings and token counts |
| `~/.agent-kit/acme-omukozi-backend/plans/` | Plan files. They are not copied into task worktrees. |
| `~/.agent-kit/acme-omukozi-backend/briefs/` | Daily briefs |
| `~/.agent-kit/acme-omukozi-backend/ctx.db` | Context index of the target repo |
| `~/.agent-kit/acme-omukozi-backend/lessons.jsonl` | Verifier lessons |
| `~/.agent-kit/acme-omukozi-backend/worktrees/<branch>/` | `git worktree add` checkouts |

Inside the target repo, local mode writes only git metadata:

| Path | What | Committed? |
| --- | --- | --- |
| `.git/info/exclude` | Appends `.agent-kit/`, the plans directory (default `docs/plans/`), and `agent-kit.json`. Repeated runs do not duplicate lines. | No. This file is git-internal and is shared by every worktree. |
| `.git/worktrees/<id>/` | Git's own worktree bookkeeping while a task checkout exists. | No. |

The target working tree gets no new tracked files. `git add -A` on a task
branch does not pick up plans, `.agent-kit/`, or `agent-kit.json`, because
`info/exclude` hides them and because plans are stored outside the worktree.
A planner that still writes `docs/plans/*.md` into the checkout has those
files moved into the external store and deleted from the repo.

Nothing else is written into the target: no `.cursor/`, no `AGENTS.md`, no
`agent-kit.json`, no `.github/workflows`, no edits to `.gitignore`.

## Prompts

Coder, verifier, and planner agents run with their cwd in the target repo or
its worktree, so they cannot see this kit's skills. In local mode the
orchestrator appends those documents to the prompt, read from the kit clone,
with YAML frontmatter removed:

| Role | Inlined from the kit |
| --- | --- |
| Coder | `skills/implement-task`, plus `rules/core.mdc` and `rules/pr-workflow.mdc` |
| Verifier | `skills/qa-review`, `skills/testing-standards`, plus the same rules |
| Planner | `skills/task-breakdown`, plus the same rules |

`rules/commit-as-user.mdc` (or `rules/commit-as-user.md`, or
`skills/commit-as-user/SKILL.md`) is included when that file exists. The
combined text is capped (`orchestrator/guidance.py`, 12_000 characters).

## Scripts

These already accept paths outside the repo. Local mode uses them that way:

```bash
python3 ~/agent-kit-cursor/scripts/worktree.py create agent/42-tax \
  --local --config ~/agent-kit-cursor/omukozi.json
# or an explicit directory:
python3 ~/agent-kit-cursor/scripts/worktree.py create agent/42-tax \
  --path ~/.agent-kit/acme-omukozi-backend/worktrees/agent-42-tax \
  --base develop

python3 ~/agent-kit-cursor/scripts/precheck.py \
  ~/.agent-kit/acme-omukozi-backend/plans/42-1.md \
  --repo ~/code/omukozi-backend --base develop

python3 ~/agent-kit-cursor/scripts/ctx.py \
  --root ~/code/omukozi-backend \
  --state-dir ~/.agent-kit/acme-omukozi-backend \
  index
```

`--base` wins, then `--config`'s `base_branch`, then `<repo>/agent-kit.json`,
then `main`. `plan.py` only parses text; precheck reads the plan file, wherever
it sits, and passes the text through.
