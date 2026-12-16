# agent-kit-cursor

A versioned kit of Cursor agents, skills, rules, and scripts that turns labelled
GitHub issues into reviewed, tested pull requests at low token cost, with
quality tracked next to volume.

All three phases of the implementation guide are built:

- **Phase 1**: plan file template, core agents and skills, rules, `precheck.py`, `worktree.py`, installer.
- **Phase 2**: context store (`ctx.py`), the orchestrator (`orchestrator/run.py`), the daily brief with
  quality and cost tracking (`orchestrator/brief.py`).
- **Phase 3**: Cloud Agents integration (`orchestrator/cloud.py`), a scheduled GitHub Actions workflow,
  and lesson accumulation (verifier lessons feed the next plans).

## Principles

- Scripts do the deterministic work; models do the judgment.
- The plan file is the handoff between agents.
- Look up, do not explore.
- Right-sized agents; skills before subagents.
- Versioned and portable: improve the kit once, reuse it everywhere.
- Tested twice: unit tests plus a manual test plan.
- Quality next to volume: track reverts, post-merge bugs, and review time.

## Architecture

Component map, the path from an `agent-ready` issue to a pull request, and the
ADRs for decisions already in the code:
[docs/architecture/README.md](docs/architecture/README.md).

## Layout

```
agents/       Cursor subagents: planner, architect, verifier, explorer
skills/       implement-task, qa-review, create-pr, testing-standards,
              architecture-review, task-breakdown, daily-brief
rules/        core.mdc and commit-as-user.mdc (always on), pr-workflow.mdc
scripts/      precheck.py, worktree.py, ctx.py, git_author.py, install.py (+ plan.py parser)
orchestrator/ run.py (pipeline), brief.py, agents.py, cloud.py, forge.py, state.py, config.py
context/      SQL migrations for the context store (SQLite, see context/README.md)
templates/    plan.md, pr-body.md, AGENTS.md.template, workflows/agent-kit-daily.yml
docs/         architecture overview and ADRs (docs/architecture/)
tests/        unit and end-to-end tests
```

## Use it in a project

```bash
python3 scripts/install.py /path/to/your/project --project your-project [--with-workflows]
```

This copies agents, skills, and rules into the project's `.cursor/`, adds a
thin `AGENTS.md` (edit the commands in it), an `agent-kit.json` that points at
this kit and includes a `git_author` block (placeholders until you set the
owner's GitHub noreply identity), a `.gitignore` entry for `.agent-kit/`, and
`docs/plans/`. Existing files are skipped unless you pass `--force`. Then open
the project in Cursor and confirm the agents and skills appear, and smoke-test
by asking the `planner` agent to plan a small issue.

## Context store

`scripts/ctx.py` replaces broad exploration with lookups. It indexes the project
(Python via `ast`, other languages via light patterns) into
`.agent-kit/ctx.db`, and keeps lessons in the committed `docs/lessons.jsonl`.

```bash
python3 scripts/ctx.py --root . index                     # incremental
python3 scripts/ctx.py --root . lookup tax rounding       # plan-ready entries
python3 scripts/ctx.py --root . map src/billing.py
python3 scripts/ctx.py --root . lessons add --paths 'tests/*' --text 'needs stripe_mock'
python3 scripts/ctx.py --root . lessons for src/billing.py
```

## Orchestrator

`orchestrator/run.py` is a plain script. It calls a model only for the planner,
architect, coder, and verifier; intake, conflict checks, worktrees, pre-checks,
commits, pushes, PRs, and labels are code. State is in `.agent-kit/state.json`
so any step can be rerun, and `.agent-kit/events.jsonl` records time and tokens.

```bash
python3 /path/to/kit/orchestrator/run.py all              # whole loop
python3 /path/to/kit/orchestrator/run.py --dry-run all    # show what would happen
python3 /path/to/kit/orchestrator/run.py status
python3 /path/to/kit/orchestrator/run.py plan | architect | code | check | qa | pr
```

The loop:

1. **Intake**: issues labelled `agent-ready` (via `gh`) that do not yet have `agent-pr-open`.
2. **Plan**: the planner gets the issue, candidate files and lessons from the context store, and the
   plan template, and writes `docs/plans/<issue>-<n>.md`. Plans missing a test command, acceptance
   criteria, files, or a manual test are rejected.
3. **Architect**: only for plans marked `architect: required`; the note is appended to the plan.
4. **Conflict check**: a wave takes up to `wave_size` tasks whose "Files to change" do not overlap.
5. **Code**: one worktree per task, in parallel. A failed pre-check or verifier verdict sends the
   findings back to the coder (up to `max_attempts`).
6. **Pre-checks** (`precheck.py`), then **QA**: the verifier sees only the plan and the diff.
   `LESSON:` lines it emits are saved to `docs/lessons.jsonl`.
7. **PR**: commit as `git_author`, push, open the PR from `templates/pr-body.md` (manual test plan included),
   swap the issue label, remove the worktree. `max_prs_per_day` caps volume. When the tip of an
   `agent/` or `cursor/` branch is already on the remote with the wrong author, the orchestrator
   amends it and updates that branch with `--force-with-lease`. The base branch stays as it is.

Requirements: `git`, an authenticated `gh`, and an agent CLI for local roles. The CLI is auto-detected
(`grok`, then `cursor-agent`/`agent`); override with `agent.command` in `agent-kit.json`, for example
`{"agent": {"command": ["my-agent", "-p", "{prompt}"]}}`.

### `agent-kit.json`

Everything is optional; defaults are in `orchestrator/config.py`.

```json
{
  "base_branch": "main",
  "wave_size": 4,
  "max_attempts": 2,
  "max_prs_per_day": 12,
  "modes": { "planner": "local", "architect": "local", "coder": "local", "verifier": "local" },
  "agent": { "models": { "coder": "composer-2", "verifier": null } },
  "cloud": { "models": { "coder": "composer-2" } },
  "git_author": {
    "name": "Your Name",
    "email": "ID+username@users.noreply.github.com",
    "co_authored_by": false
  }
}
```

`git_author` is the author and committer for every commit agents make. Set `name` and `email` to the
owner's GitHub noreply address (`ID+username@users.noreply.github.com` from the email settings) so
commits link to their profile. The installer writes those placeholders. When `name` or `email` is
missing or still a placeholder, `scripts/git_author.py` and the commit-as-user rule use
`Wagubi Brian <36948493+archibishop@users.noreply.github.com>`. `co_authored_by` defaults to false.
Commit messages include a Cursor `Co-authored-by` trailer only when it is true.

Before the first commit, run `python3 <kit>/scripts/git_author.py apply` and export the variables from
`python3 <kit>/scripts/git_author.py env` (`GIT_AUTHOR_*` and `GIT_COMMITTER_*` override git config).
Before pushing, check `git log -1 --format='%an <%ae> / %cn <%ce>'`.

Use right-sized models per role through `agent.models` (local) and `cloud.models` (cloud).

## Cloud Agents and scheduled runs

Set any role's mode to `cloud` (or pass `--cloud` for all roles, `--coder-mode cloud` for just the
coder). Cloud roles use the Cursor Cloud Agents API v1 (`orchestrator/cloud.py`): `CURSOR_API_KEY` is
read from the environment, the repository comes from `origin`, and token usage per run is read from
the usage endpoint so the brief reports real cost. Cloud coders push their own branch; the
orchestrator fetches it into a worktree, pre-checks it, verifies it, and opens the PR. Reworks reuse
the same agent as a follow-up run. Planner and verifier prompts carry everything they need inline
(plan, diff, candidate files), so they work without a local checkout. The cloud planner can return
plans as `<<<PLAN path ... >>>PLAN` blocks, which the orchestrator writes.

`python3 scripts/install.py <project> --with-workflows` installs
`.github/workflows/agent-kit-daily.yml`: weekday cron plus manual dispatch, all roles in the cloud, a
brief in the job summary, and a PR for new lessons. Its header lists the secrets and variables to set.
Locally you can schedule `run.py all` and `brief.py` with cron instead.

## Daily brief and quality tracking

`python3 orchestrator/brief.py --project .` writes `docs/briefs/<date>.md` (or `--stdout`): what
shipped, first-pass rate, reverts, post-merge bugs (issues labelled `bug` that mention an agent PR),
median open-to-merge time as a review-time proxy, median diff size, tokens per PR, what is next, and
lessons plus recurring failure reasons. Volume is never reported without those quality numbers.

## Manual daily loop (without the orchestrator)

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
6. Open the PR with the `create-pr` skill, starting from `templates/pr-body.md`. The commit author follows the commit-as-user rule.
7. End of day: run the `daily-brief` skill.

Clean up with `python3 scripts/worktree.py remove <path>`.

## Definition of done

Plan file exists and was followed; unit tests cover the change; manual test
plan present; focused tests pass; pre-checks pass; verifier returns PASS; the
PR description includes the manual test plan.

## Development

Python 3.9+ (tested on 3.12), standard library only. Tests need `git`.

```bash
python3 -m unittest discover -s tests -v
```
