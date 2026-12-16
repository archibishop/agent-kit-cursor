# Architecture

agent-kit-cursor turns GitHub issues labelled `agent-ready` into tested pull
requests. Python scripts do the deterministic work. A model is called only for
the planner, the architect, the coder, and the verifier. The plan file is the
handoff between those roles.

The kit is standard-library Python (3.9 and later; CI runs 3.12). It is copied
into a target project by [`scripts/install.py`](../../scripts/install.py). The
orchestrator then runs against that project.

This page describes the code on `main`. Open branches that are not merged are
listed at the end and are not part of the behaviour below.

## Components

```mermaid
flowchart TB
  subgraph project [Target project]
    issues[GitHub issues]
    plans[docs/plans]
    lessons[docs/lessons.jsonl]
    briefs[docs/briefs]
    kitjson[agent-kit.json]
    statedir[".agent-kit/state.json and events.jsonl"]
    ctxdb[".agent-kit/ctx.db"]
    worktrees[git worktrees]
  end

  subgraph kit [agent-kit-cursor]
    install[scripts/install.py]
    run[orchestrator/run.py]
    runner[orchestrator/agents.py]
    cloud[orchestrator/cloud.py]
    forge[orchestrator/forge.py]
    briefpy[orchestrator/brief.py]
    cfg[orchestrator/config.py]
    pre[scripts/precheck.py]
    ctxpy[scripts/ctx.py]
    wt[scripts/worktree.py]
    cursorfiles["agents/, skills/, rules/"]
  end

  install --> cursorfiles
  install --> kitjson
  kitjson --> cfg
  cfg --> run
  issues --> forge
  forge --> run
  run --> runner
  runner --> cloud
  run --> ctxpy
  ctxpy --> ctxdb
  ctxpy --> lessons
  run --> wt
  wt --> worktrees
  run --> pre
  run --> plans
  run --> statedir
  briefpy --> statedir
  briefpy --> forge
  briefpy --> briefs
  briefpy --> lessons
```

| Piece | Owns |
| --- | --- |
| [`orchestrator/run.py`](../../orchestrator/run.py) | The pipeline: intake, plan, architect, wave selection, code, precheck, QA, PR. |
| [`orchestrator/agents.py`](../../orchestrator/agents.py) | One role call, either a local agent CLI or a Cloud Agent. |
| [`orchestrator/cloud.py`](../../orchestrator/cloud.py) | HTTP client for the Cursor Cloud Agents API v1. |
| [`orchestrator/forge.py`](../../orchestrator/forge.py) | GitHub through the `gh` CLI: issues, labels, pull requests. |
| [`orchestrator/config.py`](../../orchestrator/config.py) | Defaults, deep-merged with the project's `agent-kit.json`. |
| [`orchestrator/state.py`](../../orchestrator/state.py) | `state.json` (resumable issues and tasks) and `events.jsonl` (time and tokens). |
| [`orchestrator/brief.py`](../../orchestrator/brief.py) | The daily brief: volume, quality, cost, lessons. |
| [`scripts/ctx.py`](../../scripts/ctx.py) | SQLite file index and path-scoped lessons. |
| [`scripts/plan.py`](../../scripts/plan.py) | Parser for [`templates/plan.md`](../../templates/plan.md). |
| [`scripts/precheck.py`](../../scripts/precheck.py) | Deterministic gate before the verifier. |
| [`scripts/worktree.py`](../../scripts/worktree.py) | Create, list, and remove a git worktree per task branch. |
| [`scripts/install.py`](../../scripts/install.py) | Copy agents, skills, and rules into a project. |
| [`agents/`](../../agents) | Cursor subagents: planner, architect, verifier, explorer. The explorer is not a pipeline step. |
| [`skills/`](../../skills) | Procedures the coder and the manual loop follow. There is no coder subagent file; the coder prompt tells the model to use `implement-task`. |
| [`rules/`](../../rules) | `core.mdc` (always on) and `pr-workflow.mdc`. |
| [`context/migrations/`](../../context/migrations) | Numbered SQL applied by `ctx.py`. |
| [`templates/`](../../templates) | Plan, PR body, `AGENTS.md`, and the daily GitHub Actions workflow. |

`qa-review` points at the verifier. `create-pr` and `daily-brief` are the manual
equivalents of the PR step and `brief.py`. `testing-standards`,
`task-breakdown`, and `architecture-review` are guidance skills. The pipeline
does not invoke them by name.

## End-to-end flow

`python3 orchestrator/run.py all` runs the loop. Each step is also its own
command (`intake`, `plan`, `architect`, `code`, `check`, `qa`, `pr`, `status`).
`--dry-run` still records new issues, then logs the model and git steps without
running them.

```mermaid
sequenceDiagram
  participant GH as GitHub
  participant O as run.py
  participant R as Runner
  participant P as precheck.py

  O->>GH: list open issues labelled agent-ready
  O->>R: planner, with candidates, lessons, and the plan template
  R-->>O: docs/plans files
  O->>O: reject a plan that is missing required sections
  opt architect: required
    O->>R: architect
    O->>O: append the design note and set architect: done
  end
  O->>O: pick a wave of tasks whose files do not overlap
  O->>R: coder in a worktree (wave tasks in parallel)
  O->>P: scope, size, secrets, test integrity, focused tests
  alt precheck failed, attempts left
    O->>R: coder again, with the precheck output
  else precheck passed
    O->>R: verifier, plan and diff only
    alt VERDICT FAIL or no verdict, attempts left
      O->>R: coder again, with the findings
    else VERDICT PASS
      O->>GH: commit, push, open the PR, swap labels
    end
  end
```

A rework sends the coder back through precheck and the verifier. The diagram
shows one retry, not the whole `max_attempts` loop.

1. **Intake.** `git fetch` the base branch, then `gh issue list` for the label
   `agent-ready` (configurable). Issues that also carry `agent-pr-open` are
   skipped. Issues already stored are not added again. `--issues-file` reads a
   JSON list instead of GitHub. New issues are status `new`.

2. **Plan.** For each `new` issue the planner receives the issue title and
   body, up to ten context-store hits, lessons for those paths, and the plan
   template. It must write one file per task under `docs/plans/`, named
   `<issue>-<n>.md`, and must not write code. A cloud planner that cannot
   write files may print `<<<PLAN path` … `>>>PLAN` blocks. The orchestrator
   writes a block only when the path is inside `plans_dir` and ends in `.md`.
   A plan is rejected, and the issue becomes `plan_failed`, when it has no
   test command, no manual test, no acceptance criteria, no files to change,
   or when the planner produced no files. Accepted plans become tasks with
   status `planned`.

3. **Architect.** Only a plan whose frontmatter says `architect: required`.
   The model returns a short note. The orchestrator sets `architect: done` and
   appends `## Design note`. An empty note or a failed call marks the task
   `failed`. Tasks still marked `required` are not eligible to code.
   `architect: none` skips this step.

4. **Wave.** Up to `wave_size` eligible tasks (default 4) whose "Files to
   change" entries do not overlap. Two paths overlap when they are equal, when
   one is a directory prefix of the other, or when one is a glob that matches
   the other. The loop runs at most `max_waves` waves (default 10) and stops
   early when the day's PR cap is already reached.

5. **Worktree and code.** One git worktree per task, on the plan's branch
   (default `agent/<task>`). Tasks in the wave run in parallel. The coder
   prompt is the `implement-task` procedure: tests first, only the listed
   files, run the plan's test command, commit, three-line summary. The plan
   file is copied into the worktree. See [Local and cloud runners](#local-and-cloud-runners).

6. **Precheck.** [`scripts/precheck.py`](../../scripts/precheck.py) against the
   worktree. Exit 0 moves the task to `checked`. Any failure is rework.

7. **QA.** The verifier sees the plan text and the diff against the base,
   excluding `plans_dir`, clipped at 60,000 characters. It must end with
   `VERDICT: PASS` or `VERDICT: FAIL`. The last verdict line wins. `LESSON:`
   lines are appended to `docs/lessons.jsonl` with the task's file list,
   including when the verdict is FAIL. `PASS` sets status `verified`.

8. **Rework.** A failed precheck, a verifier FAIL, a missing verdict, an agent
   error, or a worktree error increments the attempt. While `attempts` is
   below `max_attempts` (default 2) the task returns to `rework` and the
   findings (clipped at 6,000 characters) are prepended to the next coder
   prompt. At the cap the task is `failed` and no PR is opened. A cloud rework
   is a follow-up run on the same Cloud Agent.

9. **PR.** For each `verified` task, if today's opened count is still under
   `max_prs_per_day` (default 12): commit when the worktree is dirty, push the
   branch, open a PR from [`templates/pr-body.md`](../../templates/pr-body.md),
   add `agent-pr-open`, remove `agent-ready`. The title is the issue title
   plus `(#n)`. The body fills in the goal, `Closes #n`, the test command,
   the manual test, the plan path, the attempt count, and the verdict. On
   success the worktree is removed (`cleanup_worktrees`, default true) and the
   task is `pr_open`. A git or `gh` failure leaves the task `verified` so a
   later `pr` or `all` can retry it. The commit uses whatever git author is
   already configured in that environment. On `main` the orchestrator does not
   set an author.

A second `all` after every task is `pr_open` does not call the models again.
The label swap is what keeps a later intake from picking the issue up.

The automated loop ends at `pr_open`. Review comments left on the GitHub PR
are not read back into the coder. Rework in this kit is the precheck and
verifier loop before the PR exists.

The same scripts are what a person runs by hand: `worktree.py`, `precheck.py`,
the verifier, and the `create-pr` skill. That path is the manual loop in the
top-level README.

### Task status

```mermaid
stateDiagram-v2
  [*] --> new: intake stores the issue
  new --> planned: plan files accepted
  new --> plan_failed: incomplete or missing plan
  planned --> coded: coder returns
  planned --> failed: architect call fails
  coded --> checked: precheck exits 0
  coded --> rework: precheck fails, attempts remain
  coded --> failed: attempts used up
  rework --> coded: next coder attempt returns
  checked --> verified: VERDICT PASS
  checked --> rework: FAIL or no verdict, attempts remain
  checked --> failed: attempts used up
  verified --> pr_open: PR opened and labels swapped
```

A failed push or `gh pr create` leaves the task at `verified`.

Persisted files, all under the target project:

| Path | Contents |
| --- | --- |
| `.agent-kit/state.json` | Issues and tasks. Writes go to a temp file and `os.replace`. |
| `.agent-kit/events.jsonl` | One JSON object per step: time, task, step, ok, duration, tokens, estimated flag, detail (500 characters). |
| `.agent-kit/ctx.db` | File index. Git-ignored with the rest of `.agent-kit/`. |
| `docs/plans/<issue>-<n>.md` | The contract for one task. Copied into the worktree and included in the PR diff. Precheck does not treat `docs/plans/` as a scope violation. |
| `docs/lessons.jsonl` | Committed lessons. The daily workflow opens a separate PR when this file changes. |
| `docs/briefs/<date>.md` | Rendered brief. |
| `../<repo>-worktrees/<branch-slug>` | Default worktree directory, next to the clone. |

## Local and cloud runners

[`orchestrator/agents.py`](../../orchestrator/agents.py) reads `modes.<role>`
for `planner`, `architect`, `coder`, and `verifier`. Each mode is `local` or
`cloud`. `--cloud` sets every role to `cloud`. `--coder-mode` overrides the
coder only. Any other string is a config error.

**Local.** The CLI is `agent.command` if set (`{prompt}` is replaced),
otherwise auto-detect in this order: `grok`, `cursor-agent`, `agent` (an alias
of `cursor-agent`). `agent.models.<role>` is passed as `-m` (grok) or
`--model` (cursor-agent) when it is not null. The timeout is `agent.timeout_s`
(default 1800). Token counts are estimated as the character length of the
prompt plus the output, divided by 4, and the event is marked estimated.
The coder and the verifier run with their cwd set to the worktree. The
planner and the architect run with cwd set to the project. A cloud run does
not use that cwd; the prompt carries the plan and the diff.

**Cloud.** [`orchestrator/cloud.py`](../../orchestrator/cloud.py) calls
`https://api.cursor.com` (override with `cloud.api_base`). The key is the
environment variable named by `cloud.api_key_env` (`CURSOR_API_KEY`). Auth is
HTTP Basic with the key as the username. `POST /v1/agents` starts an agent on
the repo from `cloud.repo_url` or from `origin` (`git@host:path` is rewritten
to `https://host/path`) at the base ref. `autoCreatePR` is false: the
orchestrator opens the PR. The client polls `GET /v1/agents/{id}/runs/{runId}`
until the status is `FINISHED`, `ERROR`, `CANCELLED`, or `EXPIRED`, or until
`cloud.timeout_s` (default 3600). Retryable HTTP statuses are 429, 500, 502,
503, and 504. Token counts come from
`GET /v1/agents/{id}/usage?runId=`. If that call fails, the count is 0.
A rework calls `POST /v1/agents/{id}/runs` on the stored agent id.

A cloud coder is expected to push a branch. The orchestrator fetches it. If
the task already has a worktree, it fast-forwards; otherwise it adds a
worktree at `origin/<branch>` and stores that branch name. A finished run
with no branch and no worktree fails the code step. Planner and verifier
prompts carry the issue, the plan, and the diff inline, so those roles do not
need a local checkout. The scheduled workflow runs every role with `--cloud`.

## Context store

[`scripts/ctx.py`](../../scripts/ctx.py) indexes the project so the planner can
look files up. The database is `.agent-kit/ctx.db`. `index` is incremental:
a file is rewritten only when its size or mtime changes, and paths that
disappeared are deleted. The file list is `git ls-files`. If git is
unavailable, the script walks the tree and skips `.git`, `.agent-kit`,
`node_modules`, `__pycache__`, and `.venv`.

Indexed suffixes are `.py`, `.js`, `.jsx`, `.ts`, `.tsx`, `.mjs`, `.go`,
`.rs`, `.java`, `.kt`, `.rb`, `.php`, `.c`, `.h`, `.cc`, `.cpp`, `.cs`,
`.swift`, `.sh`, `.sql`, `.md`, `.yml`, `.yaml`, `.toml`, and `.json`.
Lockfiles and files larger than 200,000 bytes are skipped. Python summaries
and signatures come from `ast` (module docstring, top-level functions,
classes, and public methods). Other languages use a leading comment plus a
per-suffix regex for functions and types, capped at 12 signatures. Markdown
uses the first heading.

`lookup` scores path, basename, signatures, and summary. `map` prints one
indexed path. The planner prompt is built from those lines.

Lessons are not in SQLite. They are JSON lines in `docs/lessons.jsonl`
(`ts`, `paths`, `text`, `source`) so they are reviewed and survive a clean
checkout. `lessons for` matches a path against each lesson's globs, exact
paths, and directory prefixes. Duplicate text-and-path pairs are skipped.
The verifier writes lessons with source `verifier:<task>`.

Schema changes are files in [`context/migrations/`](../../context/migrations).
`ctx.py` applies each `*.sql` once and records the name in `schema_migrations`.
[`0001_init.sql`](../../context/migrations/0001_init.sql) creates the `files`
table. See [`context/README.md`](../../context/README.md).

There is no Django or NestJS extractor. JavaScript and TypeScript share one
generic signature pattern. Python is the only language parsed with `ast`.

## State, cost, and the daily brief

`state.json` is the resume point. Issue fields are number, title, body, url,
and status, plus `error` when planning fails. Task fields start as id, issue,
plan path, branch, files, status, attempts, feedback, and `created_at`. Later
steps add `worktree`, `agent_id` (cloud), `verdict`, `pr_url`, `pr_opened_at`,
and `fail_reason`. Code runs in a thread pool, so saves take a lock.

`events.jsonl` is append-only. Local runs flag `tokens_estimated`. Cloud runs
store the usage-API total and leave that flag false.

[`orchestrator/brief.py`](../../orchestrator/brief.py) is deterministic. It
reads state, events, lessons, merged PRs, and issues labelled `bug`, then
writes `docs/briefs/<date>.md` (or stdout). The default window is the last 24
hours. An agent PR is a merged PR whose head ref starts with `agent/` or
`cursor/` (both `branch_prefixes`), or whose URL is already in state. The
brief always prints quality beside the counts:

- merged agent PRs, and how many PRs were opened in the window
- first-pass rate: opened tasks whose `attempts` is 1
- reverts: a merged PR titled `revert…` that references an agent PR number
- post-merge bugs: `bug` issues that mention an agent PR number
- median hours from PR `createdAt` to `mergedAt`
- median additions plus deletions
- tokens by step, tokens per opened PR, and an estimated marker when any
  counted event was estimated
- tasks still open, failed tasks, the `agent-ready` queue size, lessons in
  the window, and the five most common failure reasons for `plan`, `code`,
  `precheck`, and `qa`

If `gh` fails, the brief says so and renders local state only.

The `daily-brief` skill runs this script and then adds a short narrative. It
does not recompute the numbers.

[`templates/workflows/agent-kit-daily.yml`](../../templates/workflows/agent-kit-daily.yml)
is the scheduled form. Weekday cron at 05:00 UTC, plus `workflow_dispatch`
with a dry-run input. It checks out the project and the kit (`AGENT_KIT_REPO`,
optional `AGENT_KIT_REF`), indexes the context store, runs `run.py --cloud all`,
writes the brief into the job summary, and opens `agent/lessons-<date>` when
`docs/lessons.jsonl` is dirty. The workflow's git identity on `main` is
`agent-kit[bot]`. Run artifacts are the brief, `state.json`, and
`events.jsonl`. `GH_TOKEN` is `AGENT_PR_TOKEN` when set, otherwise the default
Actions token. The workflow header notes that a default `GITHUB_TOKEN` does
not trigger other workflows on the PRs it opens.

## Installer and config

```bash
python3 scripts/install.py /path/to/project --project name [--force] [--with-workflows]
```

[`scripts/install.py`](../../scripts/install.py) copies `agents/`, `skills/`,
and `rules/` into the project's `.cursor/`. It writes `AGENTS.md` from
[`templates/AGENTS.md.template`](../../templates/AGENTS.md.template),
`agent-kit.json` with `kit_path` (absolute path of this kit) and
`base_branch`, a `.gitignore` entry for `.agent-kit/` and `*-worktrees/` when
that entry is absent, and `docs/plans/.gitkeep`. Existing files are left in
place unless `--force` is set. `--with-workflows` copies the daily workflow
into `.github/workflows/`.

`kit_path` records the kit directory the installer copied from. `AGENTS.md`
gets that same path written into its commands at install time. The pipeline
does not read `kit_path`. [`orchestrator/config.py`](../../orchestrator/config.py)
deep-merges `agent-kit.json` over these defaults:

| Key | Default | Role |
| --- | --- | --- |
| `base_branch` | `main` | Fetch, diff base, PR base. `origin/<base>` is used when that ref exists. |
| `label` / `pr_label` / `bug_label` | `agent-ready` / `agent-pr-open` / `bug` | Intake, label swap, brief. |
| `plans_dir` / `briefs_dir` / `state_dir` | `docs/plans` / `docs/briefs` / `.agent-kit` | Layout. |
| `branch_prefixes` | `agent/`, `cursor/` | Which merged PRs the brief treats as agent work. |
| `wave_size` / `max_waves` | 4 / 10 | Parallel batch and loop cap. |
| `max_attempts` | 2 | Code attempts before `failed`. |
| `max_prs_per_day` | 12 | PRs whose `pr_opened_at` is today. |
| `cleanup_worktrees` | true | Remove the worktree after a successful PR. |
| `modes` | all `local` | Per-role `local` or `cloud`. |
| `agent` | CLI `auto`, timeout 1800, null models | Local runner. |
| `cloud` | API base, `CURSOR_API_KEY`, poll 10s, timeout 3600, null models | Cloud runner. |

## Safety rails

These checks are code in [`scripts/precheck.py`](../../scripts/precheck.py) and
[`scripts/plan.py`](../../scripts/plan.py). The verifier does not replace them.
The orchestrator runs precheck with the focused tests enabled.

- **Plan shape.** A plan must have `## Test command`, `## Manual test`,
  `## Acceptance Criteria`, and at least one `## Files to change` bullet.
  The same check rejects planner output before a task is created.
- **File scope.** Every changed path, including untracked files, must equal a
  listed path, match it as a glob, or sit under a listed directory prefix.
  `docs/plans/` and the plan file itself are excluded. A clean tree is a
  failure (`no changes found`).
- **`max_lines`.** Frontmatter, default 300 when missing or not an integer.
  The count is added plus deleted lines against the base, plus the line count
  of untracked files. Plan files under `docs/plans/` are not counted.
- **Secret scan.** Added lines are matched against AWS access-key ids, private
  key blocks, GitHub token prefixes, `sk-` tokens, Slack token prefixes, and
  assignments to `api_key`, `secret`, `token`, or `password`. A hit prints the
  path and a short prefix of the line.
- **Test integrity.** On test paths (`tests/`, `test/`, `test_*`, `*_test.`,
  `.test.`, `.spec.`), a removed `assert`, `expect(`, `.should`, or
  `self.assert…` fails the check. An added skip or exclusive-run marker fails
  it (`pytest.mark.skip` / `xfail`, `pytest.skip`, `unittest.skip`,
  `it`/`test`/`describe` `.skip` or `.only`, `xit` / `xdescribe`).
- **Focused tests.** The plan's test command runs in the worktree and must
  exit 0. `--skip-tests` exists for callers; the pipeline does not pass it.
- **Plan-block path.** Cloud planner blocks written outside `plans_dir` are
  ignored.

`rules/core.mdc` states the same definition of done the verifier is prompted
to check: unit tests, a manual test plan, and a passing focused command, with
the plan as the source of truth for which files may change.

## In progress, not on main

[`cursor/commit-as-user`](https://github.com/archibishop/agent-kit-cursor/tree/cursor/commit-as-user)
is open and is not merged. It makes agents commit as the `git_author` in
`agent-kit.json` (name, email, and `co_authored_by`). Empty or placeholder
values fall back to a fixed identity inside `scripts/git_author.py`. The
branch adds that script, a `commit-as-user` rule, author env vars on the
local runner, and a publish step that amends a wrong tip author. An amend of
a branch that is already on the remote uses `--force-with-lease`, and only
for branches under `branch_prefixes`. The base branch is left alone. The
daily workflow on that branch applies `git_author` instead of
`agent-kit[bot]`. None of this runs from `main`.

No open branch adds Django or NestJS stack support. Indexing for those
stacks is the generic Python and JavaScript/TypeScript behaviour described
above.
