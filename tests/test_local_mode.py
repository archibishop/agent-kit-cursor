"""Local mode: config precedence, external paths, exclude file, prompts."""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "orchestrator"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import config as config_mod  # noqa: E402
import ctx  # noqa: E402
import guidance  # noqa: E402
import localmode  # noqa: E402
import run as orch  # noqa: E402
from state import Events, State  # noqa: E402
from test_orchestrator import FakeForge, FakeRunner, PipelineCase, write  # noqa: E402


def git(cwd, *args):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout


class ConfigPrecedence(unittest.TestCase):
    def test_defaults_then_project_then_config_then_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            write(tmp, "agent-kit.json", json.dumps({
                "base_branch": "develop",
                "wave_size": 3,
                "local_mode": False,
                "plans_dir": "docs/plans",
                "modes": {"coder": "cloud"},
            }))
            external = os.path.join(tmp, "external.json")
            with open(external, "w") as fh:
                json.dump({
                    "base_branch": "main",
                    "wave_size": 9,
                    "local_mode": True,
                    "plans_dir": "notes/plans",
                    "modes": {"verifier": "cloud"},
                }, fh)

            only_project = config_mod.load(tmp)
            self.assertEqual(only_project["base_branch"], "develop")
            self.assertEqual(only_project["wave_size"], 3)
            self.assertFalse(only_project["local_mode"])
            self.assertEqual(only_project["max_attempts"], 2)

            with_file = config_mod.load(tmp, external)
            self.assertEqual(with_file["base_branch"], "main")
            self.assertEqual(with_file["wave_size"], 9)
            self.assertTrue(with_file["local_mode"])
            self.assertEqual(with_file["plans_dir"], "notes/plans")
            self.assertEqual(with_file["modes"]["coder"], "cloud")
            self.assertEqual(with_file["modes"]["verifier"], "cloud")
            self.assertEqual(with_file["modes"]["planner"], "local")

            cli = config_mod.load(tmp, external, {"base_branch": "release", "local_mode": True})
            self.assertEqual(cli["base_branch"], "release")
            self.assertEqual(cli["wave_size"], 9)
            self.assertTrue(cli["local_mode"])

    def test_build_applies_cli_flags_over_both_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "proj")
            os.makedirs(repo)
            git(repo, "git", "init", "-b", "main")
            git(repo, "git", "config", "user.email", "t@example.com")
            git(repo, "git", "config", "user.name", "t")
            write(repo, "README.md", "hi\n")
            git(repo, "git", "add", "-A")
            git(repo, "git", "commit", "-m", "init")
            write(repo, "agent-kit.json", json.dumps({
                "base_branch": "develop", "wave_size": 2, "plans_dir": "docs/plans", "local_mode": False,
            }))
            external = os.path.join(tmp, "external.json")
            with open(external, "w") as fh:
                json.dump({"base_branch": "main", "wave_size": 8, "plans_dir": "notes/plans", "local_mode": False}, fh)
            home = os.path.join(tmp, "home")
            os.environ["AGENT_KIT_HOME"] = home
            self.addCleanup(lambda: os.environ.pop("AGENT_KIT_HOME", None))

            args = argparse.Namespace(
                config=external, local=True, base_branch="release",
                cloud=False, coder_mode=None, dry_run=True,
            )
            pipe = orch.build(repo, args)
            self.assertTrue(pipe.local)
            self.assertEqual(pipe.cfg["base_branch"], "release")
            self.assertEqual(pipe.cfg["wave_size"], 8)
            self.assertEqual(pipe.cfg["plans_dir"], "notes/plans")
            slug = localmode.repo_slug(repo)
            self.assertEqual(pipe.state.path, os.path.join(home, slug, "state.json"))
            self.assertEqual(pipe.paths["plans"], os.path.join(home, slug, "plans"))
            with open(localmode.exclude_file(repo)) as fh:
                text = fh.read()
            self.assertIn("notes/plans/", text)
            self.assertNotIn("docs/plans/", text)

            code = orch.main([
                "--project", repo, "--local", "--config", external, "--base-branch", "release", "status",
            ])
            self.assertEqual(code, 0)


class PathsAndSlug(unittest.TestCase):
    def test_slug_from_origin_and_folder_fallback(self):
        self.assertEqual(localmode.slug_from_remote("git@github.com:acme/omukozi-backend.git"), "acme-omukozi-backend")
        self.assertEqual(
            localmode.slug_from_remote("https://github.com/acme/omukozi-backend.git"),
            "acme-omukozi-backend",
        )
        self.assertEqual(
            localmode.slug_from_remote("ssh://git@github.com/acme/omukozi-backend.git"),
            "acme-omukozi-backend",
        )
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "omukozi-backend")
            os.makedirs(repo)
            git(repo, "git", "init", "-b", "main")
            self.assertEqual(localmode.repo_slug(repo), "omukozi-backend")
            git(repo, "git", "remote", "add", "origin", "https://github.com/acme/omukozi-backend.git")
            self.assertEqual(localmode.repo_slug(repo), "acme-omukozi-backend")

    def test_layout_follows_agent_kit_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "proj")
            home = os.path.join(tmp, "kit-home")
            os.makedirs(repo)
            git(repo, "git", "init", "-b", "main")
            git(repo, "git", "remote", "add", "origin", "git@github.com:acme/omukozi-backend.git")
            os.environ["AGENT_KIT_HOME"] = home
            self.addCleanup(lambda: os.environ.pop("AGENT_KIT_HOME", None))
            cfg = {
                "local_mode": True,
                "plans_dir": "docs/plans",
                "briefs_dir": "docs/briefs",
                "state_dir": ".agent-kit",
            }
            paths = localmode.layout(repo, cfg)
            root = os.path.join(home, "acme-omukozi-backend")
            self.assertEqual(paths["home"], root)
            self.assertEqual(paths["state"], root)
            self.assertEqual(paths["plans"], os.path.join(root, "plans"))
            self.assertEqual(paths["briefs"], os.path.join(root, "briefs"))
            self.assertEqual(paths["worktrees"], os.path.join(root, "worktrees"))
            self.assertEqual(paths["ctx_state"], root)
            wt = localmode.worktree_path(repo, cfg, "agent/7-1-fix")
            self.assertEqual(wt, os.path.join(root, "worktrees", "agent-7-1-fix"))

            installed = localmode.layout(repo, {**cfg, "local_mode": False})
            self.assertEqual(installed["state"], os.path.join(repo, ".agent-kit"))
            self.assertEqual(installed["plans"], os.path.join(repo, "docs/plans"))
            self.assertIsNone(installed["worktrees"])
            self.assertIsNone(installed["ctx_state"])

    def test_ctx_state_dir_stays_out_of_the_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "proj")
            state = os.path.join(tmp, "state")
            os.makedirs(root)
            write(root, "src/billing.py", '"""Tax."""\ndef calculate_tax():\n    return 1\n')
            ctx.index(root, state_dir=state)
            self.assertTrue(os.path.isfile(os.path.join(state, "ctx.db")))
            self.assertFalse(os.path.exists(os.path.join(root, ".agent-kit")))
            self.assertTrue(ctx.add_lesson(root, ["src/billing.py"], "external lesson", state_dir=state))
            self.assertTrue(os.path.isfile(os.path.join(state, "lessons.jsonl")))
            self.assertFalse(os.path.exists(os.path.join(root, "docs", "lessons.jsonl")))
            self.assertEqual(ctx.lessons_for(root, ["src/billing.py"], state_dir=state), ["external lesson"])
            self.assertEqual(ctx.lookup(root, ["tax"], state_dir=state)[0]["path"], "src/billing.py")

            script = os.path.join(ROOT, "scripts", "ctx.py")
            out = subprocess.run(
                [sys.executable, script, "--root", root, "--state-dir", state, "lessons", "for", "src/billing.py"],
                capture_output=True, text=True, check=True,
            ).stdout
            self.assertIn("external lesson", out)


class ExcludeFile(unittest.TestCase):
    def test_writer_is_idempotent_and_hides_plans_in_a_worktree(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "proj")
            os.makedirs(repo)
            git(repo, "git", "init", "-b", "main")
            git(repo, "git", "config", "user.email", "t@example.com")
            git(repo, "git", "config", "user.name", "t")
            write(repo, "README.md", "hi\n")
            git(repo, "git", "add", "-A")
            git(repo, "git", "commit", "-m", "init")

            patterns = localmode.exclude_patterns({"plans_dir": "docs/plans", "state_dir": ".agent-kit"})
            self.assertEqual(patterns, [".agent-kit/", "docs/plans/", "agent-kit.json"])
            path = localmode.ensure_exclude(repo, patterns)
            with open(path) as fh:
                once = fh.read()
            self.assertEqual(localmode.ensure_exclude(repo, patterns), path)
            with open(path) as fh:
                twice = fh.read()
            self.assertEqual(once, twice)
            lines = [line.strip() for line in once.splitlines()]
            for pattern in patterns:
                self.assertEqual(lines.count(pattern), 1, pattern)
            self.assertIn(localmode.MARKER, lines)

            localmode.ensure_exclude(repo, patterns + ["notes/plans/"])
            with open(path) as fh:
                third = fh.read()
            self.assertEqual([line.strip() for line in third.splitlines()].count(".agent-kit/"), 1)
            self.assertIn("notes/plans/", third)

            home = os.path.join(tmp, "home")
            os.environ["AGENT_KIT_HOME"] = home
            self.addCleanup(lambda: os.environ.pop("AGENT_KIT_HOME", None))
            cfg = {"local_mode": True, "plans_dir": "docs/plans", "briefs_dir": "docs/briefs", "state_dir": ".agent-kit"}
            wt = localmode.worktree_path(repo, cfg, "agent/1-plan")
            subprocess.run(["git", "worktree", "add", "-b", "agent/1-plan", wt, "HEAD"], cwd=repo, check=True)
            write(wt, "docs/plans/1.md", "# plan\n")
            write(wt, "agent-kit.json", "{}\n")
            write(wt, ".agent-kit/state.json", "{}\n")
            status = git(wt, "git", "status", "--porcelain")
            self.assertNotIn("docs/plans", status)
            self.assertNotIn("agent-kit.json", status)
            self.assertNotIn(".agent-kit", status)
            self.assertEqual(status.strip(), "")
            git(wt, "git", "add", "-A")
            cached = git(wt, "git", "diff", "--cached", "--name-only")
            self.assertEqual(cached.strip(), "")
            ignored = git(wt, "git", "check-ignore", "-v", "docs/plans/1.md")
            self.assertIn("info/exclude", ignored)
            self.assertIn("docs/plans/", ignored)


class Guidance(unittest.TestCase):
    def test_inlines_role_docs_rules_and_optional_commit_file(self):
        coder = guidance.inline_guidance("coder")
        self.assertIn("Write unit tests first for new behaviour.", coder)
        self.assertIn("Start a fresh chat when the context ring is high.", coder)
        self.assertIn("One logical change per PR.", coder)
        self.assertNotIn("name: implement-task", coder)
        # The kit ships commit-as-user.mdc; guidance includes it when present.
        self.assertIn("### rules/commit-as-user.mdc", coder)

        verifier = guidance.inline_guidance("verifier")
        self.assertIn("Follow the verifier agent instructions.", verifier)
        self.assertIn("Bug fixes require a regression test.", verifier)
        self.assertIn("### rules/core.mdc", verifier)

        planner = guidance.inline_guidance("planner")
        self.assertIn("Flag learning needs.", planner)
        self.assertIn("### rules/pr-workflow.mdc", planner)

        with tempfile.TemporaryDirectory() as tmp:
            write(tmp, "skills/implement-task/SKILL.md", "---\nname: implement-task\n---\n\nDo the task.\n")
            write(tmp, "rules/core.mdc", "---\nalwaysApply: true\n---\n\nCore rule.\n")
            write(tmp, "rules/pr-workflow.mdc", "PR rule.\n")
            write(tmp, "rules/commit-as-user.mdc", "---\n---\n\nCommit as the repository user.\n")
            text = guidance.inline_guidance("coder", kit_dir=tmp)
            self.assertIn("Do the task.", text)
            self.assertIn("Commit as the repository user.", text)
            self.assertIn("### rules/commit-as-user.mdc", text)
            self.assertNotIn("name: implement-task", text)

            write(tmp, "rules/core.mdc", "X" * 500)
            capped = guidance.inline_guidance("coder", kit_dir=tmp, limit=80)
            self.assertIn("[kit guidance truncated]", capped)
            self.assertLess(len(capped), 200)
            self.assertNotIn("X" * 500, capped)


class LocalPipeline(PipelineCase):
    def setUp(self):
        super().setUp()
        self.home = os.path.join(self._tmp.name, "kit-home")
        os.environ["AGENT_KIT_HOME"] = self.home
        self.addCleanup(lambda: os.environ.pop("AGENT_KIT_HOME", None))

    def pipeline(self, runner, **cfg_overrides):
        cfg = config_mod.merge(
            config_mod.DEFAULTS, {"local_mode": True, "cleanup_worktrees": False, **cfg_overrides},
        )
        paths = localmode.layout(self.project, cfg)
        self.forge = FakeForge([self.issue])
        self.logs = []
        self.state = State(os.path.join(paths["state"], "state.json"))
        self.events = Events(os.path.join(paths["state"], "events.jsonl"))
        return orch.Pipeline(
            self.project, cfg, self.state, self.events, self.forge, runner, log=self.logs.append,
        )


class TestLocalPipeline(LocalPipeline):
    def test_plans_stay_out_of_the_worktree_and_prompts_are_inlined(self):
        runner = FakeRunner()
        summary = self.pipeline(runner).run_all()
        self.assertEqual(summary, {"pr_open": 1}, self.logs)

        slug = localmode.repo_slug(self.project)
        home = os.path.join(self.home, slug)
        self.assertTrue(os.path.isfile(os.path.join(home, "plans", "7-1.md")))
        self.assertTrue(os.path.isfile(os.path.join(home, "state.json")))
        self.assertTrue(os.path.isfile(os.path.join(home, "events.jsonl")))
        self.assertTrue(os.path.isfile(os.path.join(home, "lessons.jsonl")))
        self.assertTrue(os.path.isfile(os.path.join(home, "ctx.db")))
        self.assertFalse(os.path.exists(os.path.join(self.project, "docs", "plans", "7-1.md")))
        self.assertFalse(os.path.isdir(os.path.join(self.project, ".agent-kit")))
        self.assertFalse(os.path.exists(os.path.join(self.project, "docs", "lessons.jsonl")))
        self.assertEqual(git(self.project, "git", "status", "--porcelain").strip(), "")

        task = self.state.tasks["7-1"]
        wt = task["worktree"]
        self.assertTrue(os.path.isdir(wt), wt)
        self.assertTrue(wt.startswith(os.path.join(home, "worktrees") + os.sep), wt)
        self.assertFalse(os.path.exists(os.path.join(wt, "docs", "plans", "7-1.md")))

        pushed = git(self.project, "git", "diff", "--name-only", "main", "origin/agent/7-1-fix-add").split()
        self.assertEqual(sorted(pushed), ["src/calc.py", "tests/test_calc.py"])
        self.assertIn("kept outside the repo", self.forge.prs[0]["body"])

        write(wt, "docs/plans/7-1.md", "# should stay untracked\n")
        write(wt, "agent-kit.json", "{}\n")
        write(wt, ".agent-kit/noise", "x\n")
        status = git(wt, "git", "status", "--porcelain")
        self.assertNotIn("docs/plans", status)
        self.assertNotIn("agent-kit.json", status)
        self.assertNotIn(".agent-kit", status)
        self.assertEqual(status.strip(), "")
        git(wt, "git", "add", "-A")
        self.assertEqual(git(wt, "git", "diff", "--cached", "--name-only").strip(), "")

        with open(localmode.exclude_file(self.project)) as fh:
            once = fh.read()
        localmode.ensure_exclude(
            self.project, localmode.exclude_patterns({"plans_dir": "docs/plans", "state_dir": ".agent-kit"}),
        )
        with open(localmode.exclude_file(self.project)) as fh:
            twice = fh.read()
        self.assertEqual(once, twice)

        by_role = {}
        for role, prompt, _cwd in runner.calls:
            by_role.setdefault(role, prompt)
        self.assertIn("Flag learning needs.", by_role["planner"])
        self.assertIn("Kit guidance", by_role["planner"])
        self.assertIn("do not create or edit files", by_role["planner"])
        self.assertIn("Write unit tests first for new behaviour.", by_role["coder"])
        self.assertIn("One logical change per PR.", by_role["coder"])
        self.assertIn("Start a fresh chat when the context ring is high.", by_role["coder"])
        self.assertIn("Bug fixes require a regression test.", by_role["verifier"])
        self.assertIn("Follow the verifier agent instructions.", by_role["verifier"])

    def test_wrapper_forces_local_mode(self):
        script = os.path.join(ROOT, "scripts", "agent-kit-local")
        env = os.environ.copy()
        env["AGENT_KIT_HOME"] = self.home
        proc = subprocess.run(
            [sys.executable, script, "--project", self.project, "status"],
            capture_output=True, text=True, env=env, check=True,
        )
        self.assertIn("local mode:", proc.stdout)
        self.assertIn(self.home, proc.stdout)
        with open(localmode.exclude_file(self.project)) as fh:
            text = fh.read()
        for pattern in (".agent-kit/", "docs/plans/", "agent-kit.json"):
            self.assertIn(pattern, text)


if __name__ == "__main__":
    unittest.main()
