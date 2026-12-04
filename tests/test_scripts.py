import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import install  # noqa: E402
import plan as planlib  # noqa: E402
import precheck  # noqa: E402
import worktree  # noqa: E402

PLAN = """---
issue: 1
task: 1-1
branch: agent/1-1-demo
max_lines: {max_lines}
---

## Goal
Demo.

## Acceptance Criteria
- [ ] adds works -> test_add

## Files to change
- src/calc.py — add
- tests/test_calc.py — cases

## Test command
{test_command}

## Manual test
1. Call add(1, 2). Expect 3.
"""


def sh(cwd, *args):
    subprocess.run(args, cwd=cwd, check=True, capture_output=True)


def write(root, rel, content):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(content)


def init_repo(root):
    sh(root, "git", "init", "-b", "main")
    sh(root, "git", "config", "user.email", "t@example.com")
    sh(root, "git", "config", "user.name", "t")
    write(root, "src/calc.py", "def add(a, b):\n    return a - b\n")
    write(
        root,
        "tests/test_calc.py",
        "from src.calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n",
    )
    sh(root, "git", "add", "-A")
    sh(root, "git", "commit", "-m", "init")


def run_precheck(root, plan_text):
    plan_path = os.path.join(root, "plan.md")
    with open(plan_path, "w") as fh:
        fh.write(plan_text)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = precheck.main([plan_path, "--repo", root, "--skip-tests"])
    os.remove(plan_path)
    return code, out.getvalue()


class PlanParsing(unittest.TestCase):
    def test_template_parses(self):
        with open(os.path.join(ROOT, "templates", "plan.md")) as fh:
            p = planlib.parse_plan(fh.read())
        self.assertEqual(p.max_lines, 300)
        self.assertEqual(p.test_command, "pytest tests/test_billing.py -q")
        self.assertEqual(p.files_to_change, ["src/billing.py", "tests/test_billing.py"])
        self.assertTrue(p.sections["manual test"])
        self.assertEqual(p.meta["architect"], "none")

    def test_section_suffix_is_stripped(self):
        p = planlib.parse_plan("## Context (from context store)\nhello\n")
        self.assertEqual(p.sections["context"], "hello")


class Precheck(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        init_repo(self.root)
        self.addCleanup(self._tmp.cleanup)

    def plan(self, max_lines=300, test_command="python -m unittest"):
        return PLAN.format(max_lines=max_lines, test_command=test_command)

    def test_passes_for_in_scope_change(self):
        write(self.root, "src/calc.py", "def add(a, b):\n    return a + b\n")
        code, out = run_precheck(self.root, self.plan())
        self.assertEqual(code, 0, out)
        self.assertIn("Pre-checks passed", out)

    def test_fails_when_no_changes(self):
        code, out = run_precheck(self.root, self.plan())
        self.assertEqual(code, 1)
        self.assertIn("no changes", out)

    def test_fails_on_out_of_scope_file(self):
        write(self.root, "src/other.py", "x = 1\n")
        code, out = run_precheck(self.root, self.plan())
        self.assertEqual(code, 1)
        self.assertIn("src/other.py", out)

    def test_fails_when_diff_too_large(self):
        write(self.root, "src/calc.py", "".join(f"x{i} = {i}\n" for i in range(50)))
        code, out = run_precheck(self.root, self.plan(max_lines=10))
        self.assertEqual(code, 1)
        self.assertIn("max_lines is 10", out)

    def test_detects_secret(self):
        write(self.root, "src/calc.py", 'API_KEY = "abcdefghijklmnop1234"\n')
        code, out = run_precheck(self.root, self.plan())
        self.assertEqual(code, 1)
        self.assertIn("possible secret", out)

    def test_detects_removed_assertion_and_added_skip(self):
        write(
            self.root,
            "tests/test_calc.py",
            "import pytest\n\n@pytest.mark.skip\ndef test_add():\n    pass\n",
        )
        code, out = run_precheck(self.root, self.plan())
        self.assertEqual(code, 1)
        self.assertIn("assertion removed", out)
        self.assertIn("skip/only marker added", out)

    def test_incomplete_plan_is_rejected(self):
        write(self.root, "src/calc.py", "def add(a, b):\n    return a + b\n")
        code, out = run_precheck(self.root, "---\nmax_lines: 300\n---\n\n## Goal\nx\n")
        self.assertEqual(code, 1)
        self.assertIn("Manual test", out)

    def test_failing_focused_tests_are_reported(self):
        plan_path = os.path.join(self.root, "plan.md")
        write(self.root, "src/calc.py", "def add(a, b):\n    return a + b\n")
        with open(plan_path, "w") as fh:
            fh.write(self.plan(test_command="python -c 'import sys; sys.exit(3)'"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = precheck.main([plan_path, "--repo", self.root])
        self.assertEqual(code, 1)
        self.assertIn("focused tests failed", out.getvalue())


class Worktree(unittest.TestCase):
    def test_create_list_remove(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "proj")
            os.makedirs(repo)
            init_repo(repo)
            path = worktree.create("agent/1-1-demo", cwd=repo)
            self.assertTrue(os.path.isdir(path))
            self.assertTrue(path.endswith("agent-1-1-demo"))
            self.assertIn("agent/1-1-demo", worktree.git("worktree", "list", cwd=repo))
            worktree.remove(path, cwd=repo)
            self.assertFalse(os.path.exists(path))


class Install(unittest.TestCase):
    def test_installs_and_does_not_clobber(self):
        with tempfile.TemporaryDirectory() as tmp:
            install.install(tmp, project="demo", with_workflows=True)
            for rel in (
                "agent-kit.json",
                ".github/workflows/agent-kit-daily.yml",
                ".cursor/agents/planner.md",
                ".cursor/skills/implement-task/SKILL.md",
                ".cursor/rules/core.mdc",
                "AGENTS.md",
                "docs/plans/.gitkeep",
            ):
                self.assertTrue(os.path.exists(os.path.join(tmp, rel)), rel)
            with open(os.path.join(tmp, "AGENTS.md")) as fh:
                agents_md = fh.read()
            self.assertIn("demo", agents_md)
            self.assertIn(os.path.join(ROOT, "scripts", "ctx.py"), agents_md)
            with open(os.path.join(tmp, ".gitignore")) as fh:
                self.assertIn(".agent-kit/", fh.read())
            write(tmp, "AGENTS.md", "custom")
            report = install.install(tmp)
            with open(os.path.join(tmp, ".gitignore")) as fh:
                self.assertEqual(fh.read().count(".agent-kit/"), 1)
            self.assertIn(("skipped", os.path.join(tmp, "AGENTS.md")), report)
            with open(os.path.join(tmp, "AGENTS.md")) as fh:
                self.assertEqual(fh.read(), "custom")


class KitContent(unittest.TestCase):
    def test_every_agent_and_skill_has_frontmatter(self):
        paths = [
            os.path.join(ROOT, "agents", f) for f in os.listdir(os.path.join(ROOT, "agents"))
        ] + [
            os.path.join(ROOT, "skills", d, "SKILL.md")
            for d in os.listdir(os.path.join(ROOT, "skills"))
        ]
        self.assertGreaterEqual(len(paths), 11)
        for path in paths:
            with open(path) as fh:
                text = fh.read()
            self.assertTrue(text.startswith("---\nname: "), path)
            self.assertIn("\ndescription: ", text, path)


if __name__ == "__main__":
    unittest.main()
