import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "orchestrator"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import agents  # noqa: E402
import brief  # noqa: E402
import cloud  # noqa: E402
import config as config_mod  # noqa: E402
import ctx  # noqa: E402
import git_author  # noqa: E402
import run as orch  # noqa: E402
from plan import parse_plan, set_meta  # noqa: E402
from state import Events, State  # noqa: E402

PLAN = """---
issue: 7
task: 7-1
branch: agent/7-1-fix-add
architect: {architect}
risk: low
max_lines: 300
---

## Goal
Make add() add instead of subtract.

## Acceptance Criteria
- [ ] add(1, 2) == 3 -> test_add_positive

## Files to change
- src/calc.py — add
- tests/test_calc.py — cases

## Test command
python3 -m unittest discover -s tests -t .

## Manual test
1. Call add(2, 2). Expect 4.
"""


def sh(cwd, *args):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout


def write(root, rel, content):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(content)
    # CPython's pyc check uses whole-second mtimes. Rewriting a same-sized
    # file in the same second (a + b vs a - b) would reuse the old bytecode.
    cache = os.path.join(os.path.dirname(path), "__pycache__")
    if os.path.isdir(cache):
        shutil.rmtree(cache)


class FakeForge:
    def __init__(self, issues):
        self.issues = issues
        self.prs = []
        self.labels = []

    def list_issues(self, label, exclude_label=None, **kw):
        return self.issues

    def create_pr(self, branch, base, title, body):
        self.prs.append({"branch": branch, "base": base, "title": title, "body": body})
        return f"https://example.test/pr/{len(self.prs)}"

    def set_labels(self, issue, add=(), remove=()):
        self.labels.append((issue, tuple(add), tuple(remove)))


class FakeRunner:
    """Scripted stand-in for agents.Runner. `coder_fixes` lists what each coder call does."""

    def __init__(self, plan_text=None, coder_steps=("good",), verdicts=("PASS",), mode="local"):
        self.plan_text = plan_text if plan_text is not None else PLAN.format(architect="none")
        self.coder_steps = list(coder_steps)
        self.verdicts = list(verdicts)
        self.mode_value = mode
        self.calls = []

    def mode(self, role):
        return self.mode_value

    def run(self, role, prompt, cwd, base_ref, agent_id=None, name=None):
        self.calls.append((role, prompt, cwd))
        if role == "planner":
            write(cwd, "docs/plans/7-1.md", self.plan_text)
            return agents.AgentResult(True, "docs/plans/7-1.md", 0.1, tokens=100, tokens_estimated=True)
        if role == "architect":
            return agents.AgentResult(True, "- Touch calc.py only", 0.1, tokens=50)
        if role == "coder":
            step = self.coder_steps.pop(0) if self.coder_steps else "good"
            if step == "good":
                stray = os.path.join(cwd, "src/other.py")
                if os.path.exists(stray):
                    os.remove(stray)
                write(cwd, "src/calc.py", "def add(a, b):\n    return a + b\n")
                with open(os.path.join(cwd, "tests/test_calc.py")) as fh:
                    existing = fh.read()
                write(cwd, "tests/test_calc.py", existing
                      + "\n\nclass Extra(unittest.TestCase):\n    def test_add_positive(self):\n"
                        "        self.assertEqual(add(2, 2), 4)\n")
            elif step == "out_of_scope":
                write(cwd, "src/other.py", "x = 1\n")
            elif step == "crash":
                return agents.AgentResult(False, "", 0.1, error="boom")
            return agents.AgentResult(True, "done", 0.1, tokens=200, tokens_estimated=True)
        verdict = self.verdicts.pop(0) if self.verdicts else "PASS"
        text = f"Reviewed.\nLESSON: calc tests must import add\nVERDICT: {verdict}"
        return agents.AgentResult(True, text, 0.1, tokens=80, tokens_estimated=True)


class PipelineCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = self._tmp.name
        self.origin = os.path.join(tmp, "origin.git")
        self.project = os.path.join(tmp, "proj")
        sh(tmp, "git", "init", "--bare", "-b", "main", self.origin)
        os.makedirs(self.project)
        sh(self.project, "git", "init", "-b", "main")
        sh(self.project, "git", "config", "user.email", "t@example.com")
        sh(self.project, "git", "config", "user.name", "t")
        write(self.project, ".gitignore", ".agent-kit/\n__pycache__/\n")
        write(self.project, "src/__init__.py", "")
        write(self.project, "tests/__init__.py", "")
        write(self.project, "src/calc.py", "def add(a, b):\n    return a - b\n")
        write(self.project, "tests/test_calc.py",
              "import unittest\nfrom src.calc import add\n\n\nclass T(unittest.TestCase):\n"
              "    def test_zero(self):\n        self.assertEqual(add(0, 0), 0)\n")
        sh(self.project, "git", "add", "-A")
        sh(self.project, "git", "commit", "-m", "init")
        sh(self.project, "git", "remote", "add", "origin", self.origin)
        sh(self.project, "git", "push", "-u", "origin", "main")
        self.issue = {"number": 7, "title": "Fix add", "body": "calc add subtracts", "url": "u", "labels": []}

    def pipeline(self, runner, **cfg_overrides):
        cfg = config_mod.merge(config_mod.DEFAULTS, cfg_overrides)
        state_dir = os.path.join(self.project, cfg["state_dir"])
        self.forge = FakeForge([self.issue])
        self.logs = []
        self.state = State(os.path.join(state_dir, "state.json"))
        self.events = Events(os.path.join(state_dir, "events.jsonl"))
        return orch.Pipeline(self.project, cfg, self.state, self.events, self.forge, runner,
                             log=self.logs.append)


class TestHappyPath(PipelineCase):
    def test_issue_becomes_pr(self):
        runner = FakeRunner()
        pipe = self.pipeline(runner)
        summary = pipe.run_all()
        self.assertEqual(summary, {"pr_open": 1}, self.logs)

        pr = self.forge.prs[0]
        self.assertEqual(pr["branch"], "agent/7-1-fix-add")
        self.assertIn("Closes #7", pr["body"])
        self.assertIn("Expect 4", pr["body"])
        self.assertIn("python3 -m unittest", pr["body"])
        self.assertEqual(self.forge.labels, [(7, ("agent-pr-open",), ("agent-ready",))])

        remote = sh(self.project, "git", "ls-remote", "--heads", "origin")
        self.assertIn("refs/heads/agent/7-1-fix-add", remote)
        files = sh(self.project, "git", "diff", "--name-only", "main", "origin/agent/7-1-fix-add").split()
        self.assertEqual(sorted(files), ["docs/plans/7-1.md", "src/calc.py", "tests/test_calc.py"])
        line = sh(self.project, "git", "log", "-1", "--format=%an <%ae> / %cn <%ce>", "origin/agent/7-1-fix-add")
        self.assertEqual(line.strip(), git_author.expected_line({}))
        coder_prompt = next(prompt for role, prompt, _cwd in runner.calls if role == "coder")
        self.assertIn(git_author.FALLBACK_EMAIL, coder_prompt)
        self.assertIn("cursoragent@cursor.com", coder_prompt)

        lessons = ctx.read_lessons(self.project)
        self.assertEqual(lessons[0]["text"], "calc tests must import add")
        self.assertEqual(lessons[0]["paths"], ["src/calc.py", "tests/test_calc.py"])

        steps = [e["step"] for e in self.events.read()]
        self.assertEqual(steps, ["plan", "code", "precheck", "qa", "pr"])
        self.assertFalse(os.path.exists(self.state.tasks["7-1"]["worktree"]))

    def test_planner_prompt_carries_context_and_template(self):
        runner = FakeRunner()
        self.pipeline(runner).run_all()
        planner_prompt = runner.calls[0][1]
        self.assertIn("src/calc.py", planner_prompt)
        self.assertIn("## Acceptance Criteria", planner_prompt)
        self.assertIn("#7: Fix add", planner_prompt)
        self.assertIn("Project stack:", planner_prompt)
        self.assertIn("pytest or Django TestCase", planner_prompt)
        self.assertIn("Jest and Supertest", planner_prompt)
        self.assertNotIn("Kit guidance", planner_prompt)
        self.assertNotIn("Flag learning needs", planner_prompt)

    def test_pr_commit_author_comes_from_config(self):
        keys = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")
        saved = {key: os.environ.get(key) for key in keys}
        os.environ.update({
            "GIT_AUTHOR_NAME": "Cursor Agent",
            "GIT_AUTHOR_EMAIL": "cursoragent@cursor.com",
            "GIT_COMMITTER_NAME": "Cursor Agent",
            "GIT_COMMITTER_EMAIL": "cursoragent@cursor.com",
        })

        def restore():
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

        self.addCleanup(restore)
        runner = FakeRunner()
        cfg = {
            "git_author": {"name": "Ada Lovelace", "email": "ada@example.com", "co_authored_by": False},
        }
        summary = self.pipeline(runner, **cfg).run_all()
        self.assertEqual(summary, {"pr_open": 1}, self.logs)
        line = sh(self.project, "git", "log", "-1", "--format=%an <%ae> / %cn <%ce>", "origin/agent/7-1-fix-add")
        self.assertEqual(line.strip(), "Ada Lovelace <ada@example.com> / Ada Lovelace <ada@example.com>")
        body = sh(self.project, "git", "log", "-1", "--format=%B", "origin/agent/7-1-fix-add")
        self.assertNotIn("cursoragent@cursor.com", body)
        prompt = next(text for role, text, _cwd in runner.calls if role == "coder")
        self.assertIn("Ada Lovelace <ada@example.com>", prompt)
        self.assertIn("Do not add a Co-authored-by trailer for Cursor", prompt)

    def test_rerun_is_idempotent(self):
        pipe = self.pipeline(FakeRunner())
        pipe.run_all()
        runner = FakeRunner()
        again = self.pipeline(runner)
        again.run_all()
        self.assertEqual(runner.calls, [])
        self.assertEqual(len(self.forge.prs), 0)


class TestRework(PipelineCase):
    def test_verifier_fail_then_pass_feeds_back_findings(self):
        runner = FakeRunner(verdicts=("FAIL", "PASS"))
        summary = self.pipeline(runner).run_all()
        self.assertEqual(summary, {"pr_open": 1}, self.logs)
        task = self.state.tasks["7-1"]
        self.assertEqual(task["attempts"], 2)
        coder_prompts = [c[1] for c in runner.calls if c[0] == "coder"]
        self.assertNotIn("previous attempt failed", coder_prompts[0])
        self.assertIn("previous attempt failed review", coder_prompts[1])
        self.assertIn("VERDICT: FAIL", coder_prompts[1])

    def test_precheck_failure_triggers_rework(self):
        runner = FakeRunner(coder_steps=("out_of_scope", "good"))
        summary = self.pipeline(runner).run_all()
        self.assertEqual(summary, {"pr_open": 1}, self.logs)
        second_prompt = [c[1] for c in runner.calls if c[0] == "coder"][1]
        self.assertIn("files changed outside plan", second_prompt)

    def test_gives_up_after_max_attempts(self):
        runner = FakeRunner(verdicts=("FAIL", "FAIL"))
        summary = self.pipeline(runner).run_all()
        self.assertEqual(summary, {"failed": 1})
        self.assertEqual(self.forge.prs, [])
        self.assertEqual(self.state.tasks["7-1"]["fail_reason"], "verifier FAIL")

    def test_agent_crash_counts_as_attempt(self):
        runner = FakeRunner(coder_steps=("crash", "good"))
        summary = self.pipeline(runner).run_all()
        self.assertEqual(summary, {"pr_open": 1}, self.logs)
        self.assertEqual(self.state.tasks["7-1"]["attempts"], 2)


class TestPlanning(PipelineCase):
    def test_incomplete_plan_is_rejected(self):
        bad = PLAN.format(architect="none").replace("## Manual test\n1. Call add(2, 2). Expect 4.\n", "")
        pipe = self.pipeline(FakeRunner(plan_text=bad))
        pipe.run_all()
        self.assertEqual(self.state.issues["7"]["status"], "plan_failed")
        self.assertIn("Manual test", self.state.issues["7"]["error"])
        self.assertEqual(self.state.tasks, {})

    def test_architect_note_is_appended_and_plan_marked_done(self):
        runner = FakeRunner(plan_text=PLAN.format(architect="required"))
        summary = self.pipeline(runner).run_all()
        self.assertEqual(summary, {"pr_open": 1}, self.logs)
        roles = [c[0] for c in runner.calls]
        self.assertLess(roles.index("architect"), roles.index("coder"))
        with open(os.path.join(self.project, "docs/plans/7-1.md")) as fh:
            text = fh.read()
        self.assertEqual(parse_plan(text).meta["architect"], "done")
        self.assertIn("## Design note\n- Touch calc.py only", text)

    def test_planner_plan_blocks_are_written_inside_plans_dir_only(self):
        pipe = self.pipeline(FakeRunner())
        output = (f"<<<PLAN docs/plans/9-1.md\n{PLAN.format(architect='none')}\n>>>PLAN\n"
                  "<<<PLAN ../escape.md\nnope\n>>>PLAN")
        pipe._write_plan_blocks(output)
        self.assertTrue(os.path.exists(os.path.join(self.project, "docs/plans/9-1.md")))
        self.assertFalse(os.path.exists(os.path.join(self.project, "..", "escape.md")))

    def test_dry_run_changes_nothing(self):
        runner = FakeRunner()
        pipe = self.pipeline(runner)
        pipe.dry = True
        pipe.run_all()
        self.assertEqual(runner.calls, [])
        self.assertEqual(self.state.issues["7"]["status"], "new")
        self.assertTrue(any("dry-run" in l for l in self.logs))


class TestBudget(PipelineCase):
    def test_daily_pr_budget_holds_back_prs(self):
        pipe = self.pipeline(FakeRunner(), max_prs_per_day=0)
        summary = pipe.run_all()
        self.assertEqual(self.forge.prs, [])
        self.assertEqual(summary, {"planned": 1})


class TestWaveSelection(unittest.TestCase):
    def test_overlap_rules(self):
        self.assertTrue(orch.overlaps("src/a.py", "src/a.py"))
        self.assertTrue(orch.overlaps("src/", "src/a.py"))
        self.assertTrue(orch.overlaps("src/*.py", "src/a.py"))
        self.assertFalse(orch.overlaps("src/a.py", "src/b.py"))
        self.assertFalse(orch.overlaps("tests/a.py", "src/"))

    def test_select_wave_skips_conflicts_and_respects_size(self):
        tasks = [
            {"id": "a", "files": ["src/a.py"]},
            {"id": "b", "files": ["src/a.py", "src/b.py"]},
            {"id": "c", "files": ["src/c.py"]},
            {"id": "d", "files": ["src/d.py"]},
        ]
        self.assertEqual([t["id"] for t in orch.select_wave(tasks, 3)], ["a", "c", "d"])
        self.assertEqual([t["id"] for t in orch.select_wave(tasks, 2)], ["a", "c"])
        self.assertEqual([t["id"] for t in orch.select_wave(tasks, 4, busy_files=["src/c.py"])], ["a", "d"])


class TestParsing(unittest.TestCase):
    def test_verdict_uses_last_marker(self):
        self.assertEqual(orch.parse_verdict("VERDICT: FAIL\nfixed\nverdict: pass"), "PASS")
        self.assertIsNone(orch.parse_verdict("no verdict here"))

    def test_lessons(self):
        self.assertEqual(orch.parse_lessons("x\nLESSON: a\n  LESSON: b\nVERDICT: PASS"), ["a", "b"])

    def test_set_meta_replaces_and_adds(self):
        text = "---\narchitect: required   # none | required | done\nrisk: low\n---\nbody\n"
        out = set_meta(text, "architect", "done")
        self.assertIn("architect: done  # none | required | done", out)
        self.assertEqual(parse_plan(out).meta["architect"], "done")
        self.assertEqual(parse_plan(set_meta(out, "extra", "1")).meta["extra"], "1")
        self.assertTrue(out.endswith("---\nbody\n"))


class TestConfigAndAgents(unittest.TestCase):
    def test_config_merges_nested_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            write(tmp, "agent-kit.json", json.dumps({"wave_size": 2, "modes": {"coder": "cloud"}}))
            cfg = config_mod.load(tmp)
        self.assertEqual(cfg["wave_size"], 2)
        self.assertEqual(cfg["modes"], {"planner": "local", "architect": "local", "coder": "cloud", "verifier": "local"})

    def test_invalid_mode_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            write(tmp, "agent-kit.json", json.dumps({"modes": {"coder": "cluod"}}))
            with self.assertRaises(ValueError):
                config_mod.load(tmp)

    def test_cli_presets_and_custom_command(self):
        argv = agents.build_argv({"cli": "grok"}, "do it", "m1")
        self.assertEqual(argv[:4], ["grok", "--no-auto-update", "-p", "do it"])
        self.assertEqual(argv[-2:], ["-m", "m1"])
        argv = agents.build_argv({"cli": "agent"}, "do it", None)
        self.assertEqual(argv[:3], ["cursor-agent", "-p", "do it"])
        self.assertEqual(agents.build_argv({"command": ["x", "--p", "{prompt}"]}, "hi", None), ["x", "--p", "hi"])

    def test_local_runner_captures_output_and_failures(self):
        class Proc:
            def __init__(self, code, out, err=""):
                self.returncode, self.stdout, self.stderr = code, out, err

        seen = {}

        def proc(*args, **kwargs):
            seen["env"] = kwargs.get("env")
            return Proc(0, " hello ")

        cfg = config_mod.merge(config_mod.DEFAULTS, {"agent": {"command": ["fake", "{prompt}"]}})
        ok = agents.Runner(cfg, ".", proc=proc)
        res = ok.run("coder", "p", ".", "main")
        self.assertTrue(res.ok)
        self.assertEqual(res.output, "hello")
        self.assertTrue(res.tokens_estimated)
        self.assertEqual(seen["env"]["GIT_AUTHOR_NAME"], git_author.FALLBACK_NAME)
        self.assertEqual(seen["env"]["GIT_AUTHOR_EMAIL"], git_author.FALLBACK_EMAIL)
        self.assertEqual(seen["env"]["GIT_COMMITTER_NAME"], git_author.FALLBACK_NAME)
        self.assertEqual(seen["env"]["GIT_COMMITTER_EMAIL"], git_author.FALLBACK_EMAIL)
        bad = agents.Runner(cfg, ".", proc=lambda *a, **k: Proc(2, "", "kaput"))
        res = bad.run("coder", "p", ".", "main")
        self.assertFalse(res.ok)
        self.assertIn("kaput", res.error)

    def test_git_author_defaults_and_merges(self):
        self.assertEqual(
            config_mod.DEFAULTS["git_author"],
            {"name": "", "email": "", "co_authored_by": False},
        )
        with tempfile.TemporaryDirectory() as tmp:
            write(tmp, "agent-kit.json", json.dumps({"git_author": {"name": "Ada", "email": "ada@example.com"}}))
            cfg = config_mod.load(tmp)
        self.assertEqual(cfg["git_author"]["name"], "Ada")
        self.assertEqual(cfg["git_author"]["email"], "ada@example.com")
        self.assertIs(cfg["git_author"]["co_authored_by"], False)


class FakeCloudApi(BaseHTTPRequestHandler):
    requests = []
    fail_first = {"count": 0}

    def log_message(self, *a):
        pass

    def _send(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        FakeCloudApi.requests.append(("POST", self.path, self.headers.get("Authorization"), body))
        if self.path == "/v1/agents":
            if FakeCloudApi.fail_first["count"] > 0:
                FakeCloudApi.fail_first["count"] -= 1
                return self._send(503, {"error": "busy"})
            return self._send(200, {"agent": {"id": "bc-1"}, "run": {"id": "run-1"}})
        if self.path == "/v1/agents/bc-1/runs":
            return self._send(200, {"run": {"id": "run-2"}})
        self._send(404, {})

    def do_GET(self):
        FakeCloudApi.requests.append(("GET", self.path, self.headers.get("Authorization"), None))
        if self.path.endswith("/usage?runId=run-1"):
            return self._send(200, {"totalUsage": {"totalTokens": 4321}})
        if "/runs/run-" in self.path:
            return self._send(200, {
                "id": "run-1", "status": "FINISHED", "result": "all done",
                "git": {"branches": [{"repoUrl": "x", "branch": "cursor/fix-1"}]},
            })
        self._send(404, {})


class TestCloudClient(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), FakeCloudApi)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        FakeCloudApi.requests = []
        FakeCloudApi.fail_first["count"] = 0

    def client(self):
        return cloud.CloudClient("key123", self.base, sleep=lambda s: None)

    def test_create_wait_usage(self):
        c = self.client()
        agent_id, run_id = c.create_agent("do it", "https://github.com/o/r", "main", model="composer-2")
        self.assertEqual((agent_id, run_id), ("bc-1", "run-1"))
        run = c.wait(agent_id, run_id, poll_s=0)
        self.assertEqual(run["status"], "FINISHED")
        self.assertEqual(c.usage_tokens(agent_id, run_id), 4321)
        method, path, auth, body = FakeCloudApi.requests[0]
        self.assertEqual(auth, "Basic a2V5MTIzOg==")
        self.assertEqual(body["repos"], [{"url": "https://github.com/o/r", "startingRef": "main"}])
        self.assertEqual(body["model"], {"id": "composer-2"})
        self.assertFalse(body["autoCreatePR"])

    def test_retries_on_503(self):
        FakeCloudApi.fail_first["count"] = 2
        self.assertEqual(self.client().create_agent("p", "u", "main"), ("bc-1", "run-1"))

    def test_missing_key_is_an_error(self):
        with self.assertRaises(cloud.CloudError):
            cloud.CloudClient("", self.base)

    def test_runner_cloud_path_returns_branch_and_tokens(self):
        cfg = config_mod.merge(config_mod.DEFAULTS, {
            "modes": {"coder": "cloud"},
            "cloud": {"api_base": self.base, "repo_url": "https://github.com/o/r", "poll_s": 0},
        })
        runner = agents.Runner(cfg, ".", cloud=self.client())
        res = runner.run("coder", "implement", ".", "origin/main", name="7-1")
        self.assertTrue(res.ok)
        self.assertEqual((res.branch, res.agent_id, res.tokens, res.output), ("cursor/fix-1", "bc-1", 4321, "all done"))
        follow = runner.run("coder", "fix it", ".", "origin/main", agent_id="bc-1")
        self.assertEqual(follow.agent_id, "bc-1")
        self.assertEqual(FakeCloudApi.requests[0][3]["repos"][0]["startingRef"], "main")
        self.assertTrue(any(r[1] == "/v1/agents/bc-1/runs" for r in FakeCloudApi.requests))


class TestPublishBranch(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = self._tmp.name
        self.origin = os.path.join(root, "origin.git")
        self.project = os.path.join(root, "proj")
        sh(root, "git", "init", "--bare", "-b", "main", self.origin)
        os.makedirs(self.project)
        sh(self.project, "git", "init", "-b", "main")
        sh(self.project, "git", "config", "user.email", "t@example.com")
        sh(self.project, "git", "config", "user.name", "t")
        write(self.project, "README.md", "hi\n")
        sh(self.project, "git", "add", "README.md")
        sh(self.project, "git", "commit", "-m", "init")
        sh(self.project, "git", "remote", "add", "origin", self.origin)
        sh(self.project, "git", "push", "-u", "origin", "main")
        self.cfg = config_mod.merge(config_mod.DEFAULTS, {
            "git_author": {"name": "Ada Lovelace", "email": "ada@example.com", "co_authored_by": False},
        })

    def cursor_env(self):
        env = os.environ.copy()
        env.update({
            "GIT_AUTHOR_NAME": "Cursor Agent",
            "GIT_AUTHOR_EMAIL": "cursoragent@cursor.com",
            "GIT_COMMITTER_NAME": "Cursor Agent",
            "GIT_COMMITTER_EMAIL": "cursoragent@cursor.com",
        })
        return env

    def commit_as_cursor(self, branch=None, push=False):
        env = self.cursor_env()
        if branch:
            sh(self.project, "git", "checkout", "-b", branch)
        write(self.project, "note.txt", "x\n")
        subprocess.run(["git", "add", "note.txt"], cwd=self.project, check=True, env=env)
        subprocess.run(
            ["git", "commit", "-m", "note\n\nCo-authored-by: Cursor <cursoragent@cursor.com>"],
            cwd=self.project, check=True, env=env, capture_output=True, text=True,
        )
        if push:
            sh(self.project, "git", "push", "-u", "origin", branch or "HEAD")

    def test_commits_configured_author_when_env_says_cursor(self):
        sh(self.project, "git", "checkout", "-b", "agent/dirty")
        write(self.project, "note.txt", "x\n")
        keys = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")
        saved = {key: os.environ.get(key) for key in keys}
        os.environ.update({key: self.cursor_env()[key] for key in keys})
        self.addCleanup(lambda: self._restore_env(saved))
        line = orch.publish_branch(
            self.project, "agent/dirty", self.cfg, "main", ["agent/", "cursor/"], message="Add note",
        )
        self.assertEqual(line, "Ada Lovelace <ada@example.com> / Ada Lovelace <ada@example.com>")
        remote = sh(self.project, "git", "log", "-1", "--format=%an <%ae> / %cn <%ce>", "origin/agent/dirty")
        self.assertEqual(remote.strip(), line)
        body = sh(self.project, "git", "log", "-1", "--format=%B", "origin/agent/dirty")
        self.assertNotIn("cursoragent@cursor.com", body)

    def test_rewrites_published_agent_tip(self):
        self.commit_as_cursor("agent/note", push=True)
        keys = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")
        saved = {key: os.environ.get(key) for key in keys}
        os.environ.update({key: self.cursor_env()[key] for key in keys})
        self.addCleanup(lambda: self._restore_env(saved))
        line = orch.publish_branch(
            self.project, "agent/note", self.cfg, "main", ["agent/", "cursor/"],
        )
        self.assertEqual(line, "Ada Lovelace <ada@example.com> / Ada Lovelace <ada@example.com>")
        remote = sh(self.project, "git", "log", "-1", "--format=%an <%ae> / %cn <%ce>", "origin/agent/note")
        self.assertEqual(remote.strip(), line)
        body = sh(self.project, "git", "log", "-1", "--format=%B", "origin/agent/note")
        self.assertNotIn("cursoragent@cursor.com", body)
        self.assertIn("note", body)

    def test_refuses_to_rewrite_base_branch(self):
        self.commit_as_cursor(push=True)
        before = sh(self.project, "git", "rev-parse", "HEAD")
        with self.assertRaises(RuntimeError) as caught:
            orch.publish_branch(self.project, "main", self.cfg, "main", ["agent/", "cursor/"])
        self.assertIn("force-push", str(caught.exception))
        self.assertEqual(sh(self.project, "git", "rev-parse", "HEAD"), before)
        self.assertEqual(sh(self.project, "git", "rev-parse", "origin/main"), before)
        identity = sh(self.project, "git", "log", "-1", "--format=%an <%ae> / %cn <%ce>")
        self.assertIn("Cursor Agent <cursoragent@cursor.com>", identity)

    def _restore_env(self, saved):
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


class TestBrief(unittest.TestCase):
    def setUp(self):
        self.since = datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc)
        self.until = self.since + datetime.timedelta(days=1)
        self.cfg = config_mod.DEFAULTS
        self.state = State(os.path.join(tempfile.mkdtemp(), "state.json"))
        self.state.tasks["7-1"] = {
            "id": "7-1", "issue": 7, "branch": "agent/7-1", "status": "pr_open", "attempts": 1,
            "pr_url": "https://x/pr/10", "pr_opened_at": "2026-12-01T09:00:00Z",
        }
        self.state.tasks["8-1"] = {
            "id": "8-1", "issue": 8, "branch": "agent/8-1", "status": "pr_open", "attempts": 2,
            "pr_url": "https://x/pr/11", "pr_opened_at": "2026-12-01T10:00:00Z",
        }
        self.state.tasks["9-1"] = {
            "id": "9-1", "issue": 9, "branch": "agent/9-1", "status": "failed", "attempts": 2,
            "fail_reason": "verifier FAIL",
        }

    def pr(self, number, title, head, created, merged, add=10, dele=5, body=""):
        return {"number": number, "title": title, "body": body, "url": f"https://x/pr/{number}",
                "headRefName": head, "createdAt": created, "mergedAt": merged,
                "additions": add, "deletions": dele}

    def test_collect_and_render(self):
        merged = [
            self.pr(10, "Fix add (#7)", "agent/7-1", "2026-12-01T09:00:00Z", "2026-12-01T11:00:00Z"),
            self.pr(11, "Other (#8)", "agent/8-1", "2026-12-01T10:00:00Z", "2026-12-01T16:00:00Z", 40, 20),
            self.pr(12, "Revert \"Fix add\"", "revert-10", "2026-12-01T12:00:00Z", "2026-12-01T12:30:00Z",
                    body="This reverts #10"),
            self.pr(13, "Human change", "alice/feature", "2026-12-01T08:00:00Z", "2026-12-01T09:00:00Z"),
        ]
        bugs = [{"number": 50, "title": "add broken after #11", "body": ""},
                {"number": 51, "title": "unrelated", "body": ""}]
        events = [
            {"ts": "2026-12-01T09:00:00Z", "task": "7-1", "step": "code", "ok": True, "tokens": 1000,
             "tokens_estimated": True, "detail": ""},
            {"ts": "2026-12-01T09:30:00Z", "task": "7-1", "step": "qa", "ok": False, "tokens": 500,
             "tokens_estimated": True, "detail": "VERDICT FAIL\nmore"},
            {"ts": "2026-11-30T09:30:00Z", "task": "old", "step": "code", "ok": True, "tokens": 9999,
             "tokens_estimated": True, "detail": ""},
        ]
        lessons = [{"ts": "2026-12-01T09:40:00Z", "paths": ["src/calc.py"], "text": "use ints"}]
        data = brief.collect(self.cfg, self.state, events, merged, bugs, lessons, self.since, self.until)

        self.assertEqual([p["number"] for p in data["merged"]], [10, 11])
        self.assertEqual(data["reverted"], [10])
        self.assertEqual(data["revert_rate"], 50)
        self.assertEqual([b["number"] for b in data["post_merge_bugs"]], [50])
        self.assertEqual(data["first_pass_rate"], 50)
        self.assertEqual(data["review_hours_median"], 4.0)
        self.assertEqual(data["diff_lines_median"], 37.5)
        self.assertEqual(data["total_tokens"], 1500)
        self.assertEqual(data["tokens_per_pr"], 750)

        text = brief.render(data, "2026-12-01", queue_size=3)
        for expected in ("# Daily brief 2026-12-01", "#10 Fix add (#7)", "Reverted: 1 (50% of merged)",
                         "bug #50", "Total tokens (estimated): 1500", "agent-ready waiting: 3",
                         "FAILED 9-1: verifier FAIL", "use ints", "1x qa: VERDICT FAIL"):
            self.assertIn(expected, text)
        self.assertNotIn("Human change", text)

    def test_empty_day(self):
        empty = State(os.path.join(tempfile.mkdtemp(), "s.json"))
        data = brief.collect(self.cfg, empty, [], [], [], [], self.since, self.until)
        text = brief.render(data, "2026-12-01")
        self.assertIn("No agent PRs merged", text)
        self.assertIn("Nothing in flight", text)
        self.assertIn("No new lessons", text)


class TestCtx(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = self._tmp.name
        write(self.root, "src/billing.py",
              '"""Invoice creation and tax calculation."""\nfrom decimal import Decimal\n\n\n'
              "def calculate_tax(amount: Decimal, region: str) -> Decimal:\n    return amount\n\n\n"
              "class Invoice:\n    def total(self) -> Decimal:\n        return Decimal(0)\n\n"
              "    def _private(self):\n        pass\n")
        write(self.root, "src/users.ts", "// User accounts\nexport function createUser(name: string) {\n}\n")
        write(self.root, "README.md", "# Demo app\n\ntext\n")
        write(self.root, "yarn.lock", "skip me\n")

    def test_index_lookup_and_map(self):
        r = ctx.index(self.root)
        self.assertEqual(r["indexed"], 3)
        rows = ctx.lookup(self.root, ["tax"])
        self.assertEqual(rows[0]["path"], "src/billing.py")
        entry = ctx.format_entry(rows[0])
        self.assertIn('- src/billing.py — "Invoice creation and tax calculation."', entry)
        self.assertIn("  def calculate_tax(amount: Decimal, region: str) -> Decimal", entry)
        self.assertIn("    def total(self) -> Decimal", entry)
        self.assertNotIn("_private", entry)
        self.assertEqual(ctx.lookup(self.root, ["createuser"])[0]["path"], "src/users.ts")
        self.assertIn("export function createUser", ctx.format_entry(ctx.map_paths(self.root, ["src/users.ts"])[0]))
        self.assertEqual(ctx.lookup(self.root, ["zzzz"]), [])

    def test_index_is_incremental_and_prunes(self):
        ctx.index(self.root)
        self.assertEqual(ctx.index(self.root)["updated"], 0)
        os.remove(os.path.join(self.root, "README.md"))
        write(self.root, "src/billing.py", '"""Changed."""\n')
        r = ctx.index(self.root)
        self.assertEqual((r["updated"], r["removed"]), (1, 1))
        self.assertEqual(ctx.map_paths(self.root, ["src/billing.py"])[0]["summary"], "Changed.")

    def test_lessons_are_scoped_deduped_and_filtered(self):
        self.assertTrue(ctx.add_lesson(self.root, ["src/billing.py", "tests/"], "needs stripe_mock"))
        self.assertFalse(ctx.add_lesson(self.root, ["tests/", "src/billing.py"], "needs stripe_mock"))
        ctx.add_lesson(self.root, ["src/*.ts"], "ts lesson")
        self.assertEqual(ctx.lessons_for(self.root, ["src/billing.py"]), ["needs stripe_mock"])
        self.assertEqual(ctx.lessons_for(self.root, ["tests/test_x.py"]), ["needs stripe_mock"])
        self.assertEqual(ctx.lessons_for(self.root, ["src/users.ts"]), ["ts lesson"])
        self.assertEqual(ctx.lessons_for(self.root, ["README.md"]), [])

    def test_cli(self):
        script = os.path.join(ROOT, "scripts", "ctx.py")
        run = lambda *a: subprocess.run([sys.executable, script, "--root", self.root, *a],
                                        capture_output=True, text=True, check=True).stdout
        self.assertIn("indexed 3 files", run("index"))
        self.assertIn("src/billing.py", run("lookup", "invoice"))
        run("lessons", "add", "--paths", "src/billing.py", "--text", "be careful")
        self.assertIn("- be careful", run("lessons", "for", "src/billing.py"))
        self.assertIn("be careful", run("lessons", "list"))


if __name__ == "__main__":
    unittest.main()
