#!/usr/bin/env python3
"""Orchestrator: moves labelled issues through plan, code, check, QA, and PR.

A plain script, not an agent: models are called only at the judgment steps
(planner, architect, coder, verifier). Everything else is code. State lives in
<project>/.agent-kit/state.json so every step is resumable.

Local mode (`--local` or `local_mode: true`) keeps that state, plus plans,
briefs, the context store, and worktrees under $AGENT_KIT_HOME/<repo-slug>/
(default ~/.agent-kit). The target repo gets no committed kit files.

Usage:
  run.py [--project DIR] [--config FILE] [--base-branch NAME] [--local]
         [--dry-run] [--cloud] [--coder-mode local|cloud] COMMAND
Commands: intake, plan, architect, code, check, qa, pr, all, status
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
KIT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(KIT, "scripts"))

import config as config_mod  # noqa: E402
import ctx  # noqa: E402
import git_author  # noqa: E402
import localmode  # noqa: E402
import stack as stacklib  # noqa: E402
import worktree  # noqa: E402
from agents import Runner  # noqa: E402
from forge import GitHub  # noqa: E402
from guidance import inline_guidance  # noqa: E402
from plan import parse_plan, set_meta  # noqa: E402
from precheck import check_plan  # noqa: E402
from state import Events, State, iso, utcnow  # noqa: E402

PRECHECK = os.path.join(KIT, "scripts", "precheck.py")
DIFF_LIMIT = 60_000
FEEDBACK_LIMIT = 6_000
STOPWORDS = {"the", "and", "for", "with", "that", "this", "from", "when", "should", "into", "not", "fix", "add", "bug", "use", "make"}
BLOCK_RE = re.compile(r"<<<PLAN (\S+)\n(.*?)\n>>>PLAN", re.DOTALL)
VERDICT_RE = re.compile(r"VERDICT:\s*(PASS|FAIL)", re.IGNORECASE)
LESSON_RE = re.compile(r"^\s*LESSON:\s*(.+)$", re.MULTILINE)

PLANNER_PROMPT = """You are the planner. Plan GitHub issue #{number}: {title}

{body}

Rules:
- Break the issue into tasks of about 300 lines or fewer, one concern each.
- Write one plan file per task to {plans_dir}/{number}-<n>.md following the template below exactly,
  with `issue: {number}`, a unique `task:`, a branch named `agent/<task>-<slug>`, and every section filled in.
- Each acceptance criterion names the test that proves it. Include the narrowest test command and a manual test.
- Use `architect: required` only for non-trivial design decisions; otherwise `architect: none`.
- If you cannot write files, print each plan as a block: a line `<<<PLAN <path>`, the file content, then a line `>>>PLAN`.
- Do not write any code. Reply with the plan file paths only.

Candidate files from the context store (look these up before exploring):
{candidates}

Lessons for those paths:
{lessons}

Plan template:
{template}

{stack_notes}
"""

ARCHITECT_PROMPT = """You are the architect. Write a short design note (modules touched, interfaces,
risks, testing implications) for this plan. Reply with the note only, in Markdown, under 40 lines.
Do not edit files.

{plan}
"""

CODER_PROMPT = """Use the implement-task procedure on this plan. Implement exactly this plan and nothing else:
write unit tests first using this repo's stack (pytest or Django TestCase, or Jest and Supertest),
change only the files listed under "Files to change", run the plan's test command,
commit your work, and finish with a 3-line summary. Do not explore outside the plan.
{feedback}
Before the first commit, set the author and committer to {author_name} <{author_email}>:
  git config user.name "{author_name}"
  git config user.email "{author_email}"
Export GIT_AUTHOR_NAME, GIT_AUTHOR_EMAIL, GIT_COMMITTER_NAME, and GIT_COMMITTER_EMAIL to the same values
(they override git config). Every commit's author and committer must be that identity.
Never commit as Cursor Agent or cursoragent@cursor.com. {coauthor_rule}
Before pushing, check `git log -1 --format='%an <%ae> / %cn <%ce>'`. If it does not match, run
`git commit --amend --reset-author --no-edit` before pushing. Never force-push a branch other people already use without the user's say-so.
The plan is at {plan_path} and is reproduced here:

{plan}
"""

VERIFIER_PROMPT = """You are the verifier. Review only; never edit. Check every acceptance criterion
against the diff (cite evidence), confirm unit tests exist for this stack (pytest or Django TestCase, or Jest and Supertest) and the test command would pass, confirm a manual
test plan is present, and look for scope creep, missing edge cases, and security issues.

End your reply with exactly one line `VERDICT: PASS` or `VERDICT: FAIL`. Before it, list each failure on its
own line, and add `LESSON: <one reusable lesson>` lines for anything future authors of these files should know.

Plan:
{plan}

Diff against {base}:
{diff}
"""


def overlaps(a, b):
    """True if two plan path specs may touch the same file."""
    import fnmatch
    if a == b:
        return True
    for x, y in ((a, b), (b, a)):
        if x.endswith("/") and y.startswith(x):
            return True
        if fnmatch.fnmatch(y, x):
            return True
    return False


def select_wave(tasks, wave_size, busy_files=()):
    """Pick up to wave_size tasks whose files do not overlap each other or busy_files."""
    chosen, taken = [], list(busy_files)
    for task in tasks:
        if len(chosen) >= wave_size:
            break
        files = task.get("files") or []
        if any(overlaps(f, t) for f in files for t in taken):
            continue
        chosen.append(task)
        taken.extend(files)
    return chosen


def parse_verdict(output):
    matches = VERDICT_RE.findall(output or "")
    return matches[-1].upper() if matches else None


def parse_lessons(output):
    return [m.strip() for m in LESSON_RE.findall(output or "")]


def clip(text, limit):
    return text if len(text) <= limit else text[:limit] + "\n[truncated]"


def sh(args, cwd, check=True, env=None):
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True, env=env)
    if check and result.returncode != 0:
        raise RuntimeError(f"{' '.join(args[:3])} failed: {(result.stderr or result.stdout).strip()}")
    return result


def _rewritable(branch, base_branch, prefixes):
    """Agent-prefixed branches can have a wrong tip author rewritten before the PR."""
    if not branch or branch == base_branch or branch in ("main", "master"):
        return False
    return any(branch.startswith(prefix) for prefix in prefixes)


def publish_branch(cwd, branch, cfg, base_branch, prefixes, message=None):
    """Commit dirty work when needed, correct the tip identity, and push.

    An already-pushed tip is updated with --force-with-lease only when its
    author must be corrected and the branch uses an agent prefix. The base
    branch is left as it is.
    """
    env = git_author.commit_env(cfg)
    git_author.apply(cwd, cfg)
    if sh(["git", "status", "--porcelain"], cwd).stdout.strip():
        if not message:
            raise RuntimeError("refusing to commit without a message")
        sh(["git", "add", "-A"], cwd, env=env)
        sh(["git", "commit", "-m", message], cwd, env=env)
    if not git_author.tip_ok(cwd, cfg):
        remote = git_author.remote_sha(cwd, branch)
        head = git_author.head_sha(cwd)
        published_tip = remote is not None and remote == head
        if published_tip and not _rewritable(branch, base_branch, prefixes):
            actual = git_author.identity_line(cwd)
            raise RuntimeError(
                f"refusing to force-push {branch} to correct author {actual}; "
                f"expected {git_author.expected_line(cfg)}"
            )
        git_author.fix_head(cwd, cfg)
        if not git_author.tip_ok(cwd, cfg):
            actual = git_author.identity_line(cwd)
            raise RuntimeError(f"refusing to push {actual}; expected {git_author.expected_line(cfg)}")
        if published_tip:
            sh(["git", "push", "--force-with-lease", "-u", "origin", branch], cwd, env=env)
            return git_author.identity_line(cwd)
    sh(["git", "push", "-u", "origin", branch], cwd, env=env)
    return git_author.identity_line(cwd)


class Pipeline:
    def __init__(self, project, cfg, state, events, forge, runner, dry_run=False, log=None, clock=utcnow):
        self.project = project
        self.cfg = cfg
        self.state = state
        self.events = events
        self.forge = forge
        self.runner = runner
        self.dry = dry_run
        self.clock = clock
        self.log = log or (lambda msg: print(msg, flush=True))
        self.plans_dir = cfg["plans_dir"]
        self.local = bool(cfg.get("local_mode"))
        self.paths = localmode.layout(project, cfg)
        if self.local:
            localmode.ensure_exclude(project, localmode.exclude_patterns(cfg))
            self.log(f"local mode: {self.paths['home']}")

    def base_ref(self):
        base = self.cfg["base_branch"]
        remote = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", f"origin/{base}"],
            cwd=self.project, capture_output=True,
        )
        return f"origin/{base}" if remote.returncode == 0 else base

    def _record(self, task_id, step, ok, res=None, detail=""):
        self.events.record(
            task_id, step, ok,
            duration_s=res.duration_s if res else 0,
            tokens=res.tokens if res else 0,
            tokens_estimated=res.tokens_estimated if res else False,
            detail=detail,
        )

    # intake

    def intake(self, issues_file=None):
        sh(["git", "fetch", "origin", self.cfg["base_branch"]], self.project, check=False)
        if issues_file:
            with open(issues_file) as fh:
                issues = json.load(fh)
        else:
            issues = self.forge.list_issues(self.cfg["label"], exclude_label=self.cfg["pr_label"])
        added = 0
        for issue in issues:
            key = str(issue["number"])
            if key in self.state.issues:
                continue
            self.state.issues[key] = {
                "number": issue["number"], "title": issue["title"],
                "body": issue.get("body") or "", "url": issue.get("url", ""), "status": "new",
            }
            added += 1
        self.state.save()
        self.log(f"intake: {added} new issue(s), {len(self.state.issues)} known")
        return added

    # plan

    def _candidates(self, issue):
        terms = [w for w in re.findall(r"[A-Za-z_]{3,}", issue["title"] + " " + issue["body"][:300])
                 if w.lower() not in STOPWORDS][:8]
        if not terms:
            return "(none)", "(none)"
        rows = ctx.lookup(self.project, terms, limit=10, state_dir=self.paths["ctx_state"])
        if not rows:
            return "(none)", "(none)"
        lessons = ctx.lessons_for(self.project, [r["path"] for r in rows], state_dir=self.paths["ctx_state"])
        return (
            "\n".join(ctx.format_entry(r) for r in rows),
            "\n".join(f"- {l}" for l in lessons) or "(none)",
        )

    def _write_plan_blocks(self, output):
        for rel, content in BLOCK_RE.findall(output or ""):
            rel = os.path.normpath(rel)
            if rel.startswith("..") or not rel.startswith(self.plans_dir + os.sep) or not rel.endswith(".md"):
                self.log(f"ignoring plan block outside {self.plans_dir}: {rel}")
                continue
            full = self._plan_file(rel)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w") as fh:
                fh.write(content.strip() + "\n")

    def _plans_for_issue(self, number):
        found = []
        pdir = self.paths["plans"]
        if not os.path.isdir(pdir):
            return found
        for name in sorted(os.listdir(pdir)):
            full = os.path.join(pdir, name)
            if not name.endswith(".md") or not os.path.isfile(full):
                continue
            rel = os.path.join(self.plans_dir, name)
            with open(full) as fh:
                plan = parse_plan(fh.read())
            if plan.meta.get("issue") == str(number):
                found.append((rel, plan))
        return found

    def _plan_file(self, logical):
        """Absolute path for a plan. In local mode this is outside the repo."""
        logical = os.path.normpath(logical)
        if os.path.isabs(logical):
            return logical
        if self.local:
            prefix = self.plans_dir.strip("/\\") + os.sep
            rest = logical[len(prefix):] if logical.startswith(prefix) else os.path.basename(logical)
            return os.path.join(self.paths["plans"], rest)
        return os.path.join(self.project, logical)

    def _harvest_project_plans(self):
        """Move plan files a planner wrote inside the repo out to the external store."""
        if not self.local:
            return
        src_dir = os.path.join(self.project, self.plans_dir)
        if not os.path.isdir(src_dir):
            return
        for dirpath, _dirnames, files in os.walk(src_dir):
            rel_dir = os.path.relpath(dirpath, src_dir)
            for name in files:
                if not name.endswith(".md"):
                    continue
                src = os.path.join(dirpath, name)
                rel_name = name if rel_dir == "." else os.path.join(rel_dir, name)
                dest = os.path.join(self.paths["plans"], rel_name)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(src) as fh:
                    data = fh.read()
                with open(dest, "w") as fh:
                    fh.write(data)
                os.remove(src)
        self._prune_empty(src_dir)

    def _prune_empty(self, start):
        project = os.path.abspath(self.project)
        current = os.path.abspath(start)
        while current.startswith(project + os.sep):
            try:
                os.rmdir(current)
            except OSError:
                break
            current = os.path.dirname(current)

    def _with_guidance(self, role, prompt):
        if not self.local:
            return prompt
        text = inline_guidance(role, KIT)
        if not text:
            return prompt
        return (
            prompt.rstrip()
            + "\n\nKit guidance (these files are not installed in the target repo; follow this text):\n\n"
            + text
            + "\n"
        )

    def _create_worktree(self, branch, base):
        path = localmode.worktree_path(self.project, self.cfg, branch) if self.local else None
        return worktree.create(branch, path=path, base=base, cwd=self.project)

    def plan(self):
        with open(os.path.join(KIT, "templates", "plan.md")) as fh:
            template = fh.read()
        for issue in sorted((i for i in self.state.issues.values() if i["status"] == "new"),
                            key=lambda i: i["number"]):
            n = issue["number"]
            if self.dry:
                self.log(f"[dry-run] would run planner for #{n}: {issue['title']}")
                continue
            candidates, lessons = self._candidates(issue)
            prompt = PLANNER_PROMPT.format(
                number=n, title=issue["title"], body=issue["body"] or "(no description)",
                plans_dir=self.plans_dir, candidates=candidates, lessons=lessons, template=template,
                stack_notes=stacklib.instructions(self.cfg),
            )
            if self.local:
                prompt += (
                    "\nLocal mode: do not create or edit files in the target repository. "
                    f"Emit each plan only as a <<<PLAN {self.plans_dir}/<file>.md block. "
                    "The orchestrator stores plans outside the repo.\n"
                )
            prompt = self._with_guidance("planner", prompt)
            res = self.runner.run("planner", prompt, self.project, self.base_ref(), name=f"plan #{n}")
            if res.ok:
                self._write_plan_blocks(res.output)
            self._harvest_project_plans()
            if not res.ok:
                issue.update(status="plan_failed", error=res.error)
                self._record(f"issue-{n}", "plan", False, res, res.error)
                self.state.save()
                continue
            plans = self._plans_for_issue(n)
            problems = [f"{rel}: {p}" for rel, pl in plans for p in check_plan(pl)]
            if not plans:
                problems = ["planner produced no plan files"]
            if problems:
                issue.update(status="plan_failed", error="; ".join(problems))
                self._record(f"issue-{n}", "plan", False, res, issue["error"])
                self.log(f"plan #{n} rejected: {issue['error']}")
            else:
                for rel, pl in plans:
                    task_id = pl.meta.get("task") or os.path.splitext(os.path.basename(rel))[0]
                    self.state.tasks.setdefault(task_id, {
                        "id": task_id, "issue": n, "plan": rel,
                        "branch": pl.meta.get("branch") or f"agent/{task_id}",
                        "files": pl.files_to_change, "status": "planned", "attempts": 0,
                        "feedback": "", "created_at": iso(self.clock()),
                    })
                issue["status"] = "planned"
                self._record(f"issue-{n}", "plan", True, res, f"{len(plans)} plan(s)")
                self.log(f"plan #{n}: {len(plans)} task(s)")
            self.state.save()

    # architect

    def _plan_path(self, task):
        return self._plan_file(task["plan"])

    def _plan_text(self, task):
        with open(self._plan_path(task)) as fh:
            return fh.read()

    def needs_architect(self, task):
        return parse_plan(self._plan_text(task)).meta.get("architect") == "required"

    def architect(self):
        for task in list(self.state.tasks.values()):
            if task["status"] != "planned" or not self.needs_architect(task):
                continue
            if self.dry:
                self.log(f"[dry-run] would run architect for {task['id']}")
                continue
            text = self._plan_text(task)
            res = self.runner.run("architect", ARCHITECT_PROMPT.format(plan=text), self.project,
                                  self.base_ref(), name=f"architect {task['id']}")
            self._record(task["id"], "architect", res.ok, res, res.error)
            if not res.ok or not res.output.strip():
                task.update(status="failed", fail_reason=f"architect: {res.error or 'empty note'}")
            else:
                updated = set_meta(text, "architect", "done").rstrip() + f"\n\n## Design note\n{res.output.strip()}\n"
                with open(self._plan_path(task), "w") as fh:
                    fh.write(updated)
            self.state.save()

    # code

    def eligible(self):
        tasks = [t for t in self.state.tasks.values()
                 if t["status"] in ("planned", "rework") and not self.needs_architect(t)]
        return sorted(tasks, key=lambda t: (t["created_at"], t["id"]))

    def _sync_plan(self, task):
        """Copy the plan into the worktree. Local mode keeps it outside so it cannot be committed."""
        if self.local:
            return self._plan_path(task)
        dest = os.path.join(task["worktree"], task["plan"])
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "w") as fh:
            fh.write(self._plan_text(task))
        return dest

    def _rework_or_fail(self, task, reason, feedback):
        with self.state.lock:
            if task["attempts"] < self.cfg["max_attempts"]:
                task.update(status="rework", feedback=clip(feedback, FEEDBACK_LIMIT))
            else:
                task.update(status="failed", fail_reason=reason, feedback=clip(feedback, FEEDBACK_LIMIT))
            self.state.save()
        self.log(f"{task['id']}: {reason} -> {task['status']}")

    def _code_one(self, task):
        base = self.base_ref()
        task["attempts"] += 1
        feedback = ""
        if task.get("feedback"):
            feedback = f"\nThe previous attempt failed review. Fix only these findings:\n{task['feedback']}\n"
        author = git_author.resolve(self.cfg)
        shown = self._plan_path(task) if self.local else task["plan"]
        prompt = CODER_PROMPT.format(
            feedback=feedback, plan_path=shown, plan=self._plan_text(task),
            author_name=author["name"], author_email=author["email"],
            coauthor_rule=git_author.coauthor_instruction(self.cfg),
        )
        if self.local:
            prompt += (
                "\nThe implement-task procedure is inlined below. "
                "Do not look for skills or rules inside this repo, and do not commit plan files.\n"
            )
        prompt = self._with_guidance("coder", prompt)
        cloud = self.runner.mode("coder") == "cloud"
        try:
            if cloud:
                res = self.runner.run("coder", prompt, self.project, base, agent_id=task.get("agent_id"),
                                      name=f"{task['id']}")
                task["agent_id"] = res.agent_id or task.get("agent_id")
                if res.ok and not (res.branch or task.get("worktree")):
                    res.ok, res.error = False, "cloud agent pushed no branch"
                if res.ok:
                    branch = res.branch or task["branch"]
                    sh(["git", "fetch", "origin", branch], self.project)
                    if task.get("worktree") and os.path.isdir(task["worktree"]):
                        sh(["git", "merge", "--ff-only", "FETCH_HEAD"], task["worktree"])
                    else:
                        task["branch"] = branch
                        task["worktree"] = self._create_worktree(branch, f"origin/{branch}")
            else:
                if not (task.get("worktree") and os.path.isdir(task["worktree"])):
                    task["worktree"] = self._create_worktree(task["branch"], base)
                self._sync_plan(task)
                res = self.runner.run("coder", prompt, task["worktree"], base, name=task["id"])
        except RuntimeError as exc:
            self._record(task["id"], "code", False, detail=str(exc))
            self._rework_or_fail(task, "code step error", str(exc))
            return
        self._record(task["id"], "code", res.ok, res, res.error)
        if not res.ok:
            self._rework_or_fail(task, "agent error", res.error)
            return
        self._sync_plan(task)
        with self.state.lock:
            task.update(status="coded", feedback="")
            self.state.save()

    def code(self, tasks):
        if self.dry:
            for t in tasks:
                self.log(f"[dry-run] would code {t['id']} on {t['branch']}")
            return
        with ThreadPoolExecutor(max_workers=max(1, len(tasks))) as pool:
            list(pool.map(self._code_one, tasks))

    # check

    def check(self):
        for task in [t for t in self.state.tasks.values() if t["status"] == "coded"]:
            if self.dry:
                self.log(f"[dry-run] would pre-check {task['id']}")
                continue
            start = time.monotonic()
            plan_in_wt = self._sync_plan(task)
            result = subprocess.run(
                [sys.executable, PRECHECK, plan_in_wt, "--repo", task["worktree"], "--base", self.base_ref()],
                capture_output=True, text=True,
            )
            out = (result.stdout + result.stderr).strip()
            self.events.record(task["id"], "precheck", result.returncode == 0,
                               duration_s=time.monotonic() - start, detail="" if result.returncode == 0 else out)
            if result.returncode == 0:
                task["status"] = "checked"
                self.state.save()
            else:
                self._rework_or_fail(task, "precheck failed", out)

    # qa

    def _diff(self, task):
        sh(["git", "add", "-A"], task["worktree"])
        out = sh(["git", "diff", self.base_ref(), "--", ".", f":(exclude){self.plans_dir}"],
                 task["worktree"]).stdout
        return clip(out, DIFF_LIMIT)

    def qa(self):
        for task in [t for t in self.state.tasks.values() if t["status"] == "checked"]:
            if self.dry:
                self.log(f"[dry-run] would verify {task['id']}")
                continue
            prompt = VERIFIER_PROMPT.format(
                plan=self._plan_text(task), base=self.base_ref(), diff=self._diff(task))
            prompt = self._with_guidance("verifier", prompt)
            res = self.runner.run("verifier", prompt, task["worktree"], self.base_ref(),
                                  name=f"verify {task['id']}")
            verdict = parse_verdict(res.output) if res.ok else None
            self._record(task["id"], "qa", verdict == "PASS", res, verdict or res.error or "no verdict")
            for lesson in parse_lessons(res.output):
                ctx.add_lesson(
                    self.project, task["files"], lesson,
                    source=f"verifier:{task['id']}", now=self.clock(),
                    state_dir=self.paths["ctx_state"],
                )
            if verdict == "PASS":
                task.update(status="verified", verdict="PASS")
                self.state.save()
            else:
                reason = "verifier FAIL" if verdict else "verifier gave no verdict"
                self._rework_or_fail(task, reason, res.output or res.error)

    # pr

    def prs_today(self):
        today = self.clock().strftime("%Y-%m-%d")
        return sum(1 for t in self.state.tasks.values() if t.get("pr_opened_at", "").startswith(today))

    def _pr_body(self, task):
        plan = parse_plan(self._plan_text(task))
        with open(os.path.join(KIT, "templates", "pr-body.md")) as fh:
            body = fh.read()
        goal = plan.sections.get("goal", "").strip() or task["id"]
        values = {
            "goal": goal, "issue": task["issue"], "test_command": plan.test_command,
            "manual_test": plan.sections.get("manual test", "").strip(),
            "plan_path": (
                f"{task['plan']} (kept outside the repo in local mode)" if self.local else task["plan"]
            ),
            "attempts": task["attempts"], "verdict": task.get("verdict", "n/a"),
        }
        for key, value in values.items():
            body = body.replace("{{" + key + "}}", str(value))
        return body

    def open_prs(self):
        verified = [t for t in self.state.tasks.values() if t["status"] == "verified"]
        for task in verified:
            if self.prs_today() >= self.cfg["max_prs_per_day"]:
                self.log(f"daily PR budget ({self.cfg['max_prs_per_day']}) reached; {task['id']} waits")
                continue
            issue = self.state.issues.get(str(task["issue"]), {})
            title = f"{issue.get('title', task['id'])} (#{task['issue']})"
            if self.dry:
                self.log(f"[dry-run] would open PR for {task['id']}: {title}")
                continue
            wt = task["worktree"]
            try:
                publish_branch(
                    wt, task["branch"], self.cfg,
                    base_branch=self.cfg["base_branch"],
                    prefixes=self.cfg["branch_prefixes"],
                    message=title,
                )
                url = self.forge.create_pr(task["branch"], self.cfg["base_branch"], title, self._pr_body(task))
                self.forge.set_labels(task["issue"], add=[self.cfg["pr_label"]], remove=[self.cfg["label"]])
            except Exception as exc:  # forge or git failure: keep the task verified so it can be retried
                self._record(task["id"], "pr", False, detail=str(exc))
                self.log(f"{task['id']}: PR failed: {exc}")
                continue
            task.update(status="pr_open", pr_url=url, pr_opened_at=iso(self.clock()))
            self._record(task["id"], "pr", True, detail=url)
            self.log(f"{task['id']}: PR opened {url}")
            if self.cfg["cleanup_worktrees"]:
                try:
                    worktree.remove(wt, force=True, cwd=self.project)
                except RuntimeError:
                    pass
            self.state.save()

    # loop

    def run_all(self, issues_file=None):
        self.intake(issues_file)
        self.plan()
        self.architect()
        for wave_no in range(1, self.cfg["max_waves"] + 1):
            if self.prs_today() >= self.cfg["max_prs_per_day"]:
                break
            wave = select_wave(self.eligible(), self.cfg["wave_size"])
            if not wave:
                break
            self.log(f"wave {wave_no}: {', '.join(t['id'] for t in wave)}")
            self.code(wave)
            self.check()
            self.qa()
            self.open_prs()
        self.open_prs()
        return self.summary()

    def summary(self):
        counts = {}
        for task in self.state.tasks.values():
            counts[task["status"]] = counts.get(task["status"], 0) + 1
        return counts

    def status_lines(self):
        lines = []
        if self.local:
            lines.append(f"local mode: {self.paths['home']}")
        for issue in sorted(self.state.issues.values(), key=lambda i: i["number"]):
            lines.append(f"issue #{issue['number']:<5} {issue['status']:<12} {issue['title'][:60]}")
        for task in sorted(self.state.tasks.values(), key=lambda t: t["id"]):
            extra = task.get("pr_url") or task.get("fail_reason", "")
            lines.append(f"task  {task['id']:<10} {task['status']:<10} attempts={task['attempts']} {extra}")
        return lines


def build(project, args):
    overrides = {}
    if getattr(args, "base_branch", None):
        overrides["base_branch"] = args.base_branch
    if getattr(args, "local", False):
        overrides["local_mode"] = True
    cfg = config_mod.load(project, getattr(args, "config", None), overrides or None)
    if getattr(args, "cloud", False):
        cfg["modes"] = {role: "cloud" for role in cfg["modes"]}
    if getattr(args, "coder_mode", None):
        cfg["modes"]["coder"] = args.coder_mode
    paths = localmode.layout(project, cfg)
    return Pipeline(
        project, cfg,
        State(os.path.join(paths["state"], "state.json")),
        Events(os.path.join(paths["state"], "events.jsonl")),
        GitHub(cwd=project),
        Runner(cfg, project),
        dry_run=args.dry_run,
    )


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project", default=".")
    ap.add_argument("--config", help="config file applied after <project>/agent-kit.json")
    ap.add_argument("--base-branch", help="override base_branch from config")
    ap.add_argument("--local", action="store_true",
                    help="keep state, plans, briefs, and worktrees outside the target repo")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--cloud", action="store_true", help="run every role as a Cloud Agent")
    ap.add_argument("--coder-mode", choices=["local", "cloud"])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("intake", "all"):
        p = sub.add_parser(name)
        p.add_argument("--issues-file", help="read issues from a JSON file instead of GitHub")
    for name in ("plan", "architect", "code", "check", "qa", "pr", "status"):
        sub.add_parser(name)
    args = ap.parse_args(argv)

    project = os.path.abspath(args.project)
    pipe = build(project, args)
    try:
        if args.cmd == "intake":
            pipe.intake(args.issues_file)
        elif args.cmd == "plan":
            pipe.plan()
        elif args.cmd == "architect":
            pipe.architect()
        elif args.cmd == "code":
            pipe.code(select_wave(pipe.eligible(), pipe.cfg["wave_size"]))
        elif args.cmd == "check":
            pipe.check()
        elif args.cmd == "qa":
            pipe.qa()
        elif args.cmd == "pr":
            pipe.open_prs()
        elif args.cmd == "all":
            print(json.dumps(pipe.run_all(args.issues_file), indent=2))
        elif args.cmd == "status":
            print("\n".join(pipe.status_lines()) or "nothing tracked yet")
    except Exception as exc:  # surface forge/cloud/config errors without a traceback
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
