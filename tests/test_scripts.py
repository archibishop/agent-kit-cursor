import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import git_author  # noqa: E402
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

    def test_base_defaults_to_agent_kit_json(self):
        write(self.root, "agent-kit.json", '{"base_branch": "develop"}\n')
        sh(self.root, "git", "add", "-A")
        sh(self.root, "git", "commit", "-m", "config")
        sh(self.root, "git", "branch", "develop")
        code, out = run_precheck(self.root, self.plan())
        self.assertEqual(code, 1)
        self.assertIn("against develop", out)

    def test_spec_and_e2e_spec_files(self):
        self.assertTrue(precheck.is_test_file("src/app.service.spec.ts"))
        self.assertTrue(precheck.is_test_file("src/app.e2e-spec.ts"))
        self.assertTrue(precheck.is_test_file("test/app.e2e-spec.ts"))
        self.assertFalse(precheck.is_test_file("src/app.service.ts"))
        skipped = precheck.check_test_integrity([
            ("src/a.spec.ts", "+", "fdescribe('x', () => {})"),
            ("src/a.service.ts", "+", "it.skip('not a test file')"),
        ])
        self.assertEqual(len(skipped), 1)
        self.assertIn("fdescribe", skipped[0])

        spec = "src/app.service.spec.ts"
        e2e = "src/app.e2e-spec.ts"
        write(self.root, spec, "it('works', () => {\n  expect(1).toBe(1);\n});\n")
        write(self.root, e2e, "it('e2e', () => {\n  expect(true).toBe(true);\n});\n")
        sh(self.root, "git", "add", "-A")
        sh(self.root, "git", "commit", "-m", "specs")
        write(self.root, spec, "it.skip('works', () => {\n});\n")
        write(self.root, e2e, "xtest('e2e', () => {\n});\n")
        plan = self.plan().replace(
            "- src/calc.py — add\n- tests/test_calc.py — cases\n",
            "- src/app.service.spec.ts — unit\n- src/app.e2e-spec.ts — e2e\n",
        )
        code, out = run_precheck(self.root, plan)
        self.assertEqual(code, 1, out)
        self.assertIn("assertion removed", out)
        self.assertIn("skip/only marker added", out)
        self.assertIn("app.service.spec.ts", out)
        self.assertIn("app.e2e-spec.ts", out)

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

    def test_plan_outside_the_repo(self):
        write(self.root, "src/calc.py", "def add(a, b):\n    return a + b\n")
        with tempfile.TemporaryDirectory() as outside:
            plan_path = os.path.join(outside, "plan.md")
            with open(plan_path, "w") as fh:
                fh.write(self.plan())
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = precheck.main([plan_path, "--repo", self.root, "--skip-tests", "--base", "main"])
            self.assertEqual(code, 0, out.getvalue())

    def test_config_file_base_overrides_agent_kit_json(self):
        sh(self.root, "git", "branch", "develop")
        write(self.root, "agent-kit.json", '{"base_branch": "main"}\n')
        sh(self.root, "git", "add", "-A")
        sh(self.root, "git", "commit", "-m", "config")
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            fh.write('{"base_branch": "develop"}\n')
            external = fh.name
        self.addCleanup(os.remove, external)
        with tempfile.TemporaryDirectory() as outside:
            plan_path = os.path.join(outside, "plan.md")
            with open(plan_path, "w") as fh:
                fh.write(self.plan())
            out = io.StringIO()
            err = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = precheck.main([plan_path, "--repo", self.root, "--skip-tests", "--config", external])
        self.assertEqual(code, 1, out.getvalue() + err.getvalue())
        self.assertIn("agent-kit.json", out.getvalue())
        self.assertNotIn("against main", out.getvalue())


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

    def test_external_path_and_local_flag_honour_base(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "proj")
            os.makedirs(repo)
            init_repo(repo)
            sh(repo, "git", "checkout", "-b", "develop")
            write(repo, "develop.txt", "develop\n")
            sh(repo, "git", "add", "-A")
            sh(repo, "git", "commit", "-m", "develop")
            sh(repo, "git", "checkout", "main")
            outside = os.path.join(tmp, "outside-wt")
            cfg = os.path.join(tmp, "kit.json")
            with open(cfg, "w") as fh:
                fh.write('{"base_branch": "develop"}\n')
            home = os.path.join(tmp, "home")
            previous = os.getcwd()
            os.environ["AGENT_KIT_HOME"] = home
            os.chdir(repo)
            try:
                code = worktree.main(["create", "agent/manual", "--path", outside, "--base", "develop"])
                self.assertEqual(code, 0, "external --path create failed")
                self.assertTrue(os.path.isfile(os.path.join(outside, "develop.txt")))
                code = worktree.main(["create", "agent/from-config", "--local", "--config", cfg])
                self.assertEqual(code, 0, "local create failed")
            finally:
                os.chdir(previous)
                os.environ.pop("AGENT_KIT_HOME", None)
            local_wt = os.path.join(home, "proj", "worktrees", "agent-from-config")
            self.assertTrue(os.path.isfile(os.path.join(local_wt, "develop.txt")))
            with open(os.path.join(repo, ".git", "info", "exclude")) as fh:
                text = fh.read()
            self.assertIn(".agent-kit/", text)
            self.assertIn("docs/plans/", text)
            self.assertIn("agent-kit.json", text)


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
            self.assertIn("git_author.py apply", agents_md)
            with open(os.path.join(tmp, "agent-kit.json")) as fh:
                cfg = json.loads(fh.read())
            self.assertEqual(cfg["git_author"]["name"], git_author.PLACEHOLDER_NAME)
            self.assertEqual(cfg["git_author"]["email"], git_author.PLACEHOLDER_EMAIL)
            self.assertIs(cfg["git_author"]["co_authored_by"], False)
            self.assertNotIn(git_author.FALLBACK_EMAIL, json.dumps(cfg))
            self.assertTrue(os.path.exists(os.path.join(tmp, ".cursor", "rules", "commit-as-user.mdc")))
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

    def test_commit_as_user_is_wired_through_the_kit(self):
        with open(os.path.join(ROOT, "rules", "commit-as-user.mdc")) as fh:
            rule = fh.read()
        self.assertIn("alwaysApply: true", rule)
        self.assertIn(git_author.FALLBACK_EMAIL, rule)
        self.assertIn("cursoragent@cursor.com", rule)
        self.assertIn("git commit --amend --reset-author --no-edit", rule)
        self.assertIn("Co-authored-by", rule)
        self.assertIn("git log -1 --format='%an <%ae> / %cn <%ce>'", rule)
        for rel in ("skills/implement-task/SKILL.md", "skills/create-pr/SKILL.md", "rules/pr-workflow.mdc"):
            with open(os.path.join(ROOT, rel)) as fh:
                self.assertIn("commit-as-user", fh.read(), rel)
        with open(os.path.join(ROOT, "templates", "workflows", "agent-kit-daily.yml")) as fh:
            workflow = fh.read()
        self.assertIn("git_author.py apply", workflow)
        self.assertNotIn("agent-kit[bot]", workflow)
        with open(os.path.join(ROOT, "README.md")) as fh:
            readme = fh.read()
        self.assertIn(git_author.FALLBACK_EMAIL, readme)
        self.assertIn(git_author.PLACEHOLDER_EMAIL, readme)


class GitAuthor(unittest.TestCase):
    def test_placeholders_fall_back_and_real_values_win(self):
        self.assertEqual(git_author.resolve({})["name"], git_author.FALLBACK_NAME)
        self.assertEqual(git_author.resolve({})["email"], git_author.FALLBACK_EMAIL)
        self.assertFalse(git_author.resolve({})["co_authored_by"])
        placeholder = {"git_author": {
            "name": git_author.PLACEHOLDER_NAME,
            "email": git_author.PLACEHOLDER_EMAIL,
            "co_authored_by": False,
        }}
        self.assertEqual(git_author.resolve(placeholder)["email"], git_author.FALLBACK_EMAIL)
        partial = {"git_author": {"name": "Ada Lovelace", "email": git_author.PLACEHOLDER_EMAIL}}
        self.assertEqual(git_author.resolve(partial)["name"], git_author.FALLBACK_NAME)
        cfg = {"git_author": {"name": "Ada Lovelace", "email": "ada@example.com", "co_authored_by": "true"}}
        author = git_author.resolve(cfg)
        self.assertEqual((author["name"], author["email"], author["co_authored_by"]),
                         ("Ada Lovelace", "ada@example.com", True))
        self.assertIn("allowed", git_author.coauthor_instruction(cfg))
        self.assertIn("Do not add", git_author.coauthor_instruction({}))

    def test_strip_cursor_trailer_keeps_other_authors(self):
        message = (
            "Fix add\n\n"
            "Co-authored-by: Wagubi Brian <archibishop@users.noreply.github.com>\n"
            "Co-authored-by: Cursor <cursoragent@cursor.com>\n"
            "Co-authored-by: Cursor Agent <cursoragent@cursor.com>\n"
        )
        stripped = git_author.strip_cursor_trailer(message)
        self.assertIn("Wagubi Brian <archibishop@users.noreply.github.com>", stripped)
        self.assertNotIn("cursoragent@cursor.com", stripped)
        self.assertIn("Fix add", stripped)
        self.assertEqual(git_author.strip_cursor_trailer("Fix add\n"), "Fix add\n")

    def test_env_exports_quote_the_name(self):
        cfg = {"git_author": {"name": "Ada Lovelace", "email": "ada@example.com"}}
        shell = git_author.shell_exports(cfg)
        self.assertIn("export GIT_AUTHOR_NAME='Ada Lovelace'\n", shell)
        self.assertIn("export GIT_COMMITTER_EMAIL=ada@example.com\n", shell)
        github = git_author.github_env(cfg)
        self.assertIn("GIT_AUTHOR_NAME=Ada Lovelace\n", github)

    def test_fix_head_resets_author_and_cursor_trailer(self):
        with tempfile.TemporaryDirectory() as tmp:
            init_repo(tmp)
            env = os.environ.copy()
            env.update({
                "GIT_AUTHOR_NAME": "Cursor Agent",
                "GIT_AUTHOR_EMAIL": "cursoragent@cursor.com",
                "GIT_COMMITTER_NAME": "Cursor Agent",
                "GIT_COMMITTER_EMAIL": "cursoragent@cursor.com",
            })
            write(tmp, "note.txt", "x\n")
            sh(tmp, "git", "add", "note.txt")
            subprocess.run(
                ["git", "commit", "-m", "note\n\nCo-authored-by: Cursor <cursoragent@cursor.com>"],
                cwd=tmp, check=True, env=env, capture_output=True, text=True,
            )
            cfg = {"git_author": {"name": "Ada Lovelace", "email": "ada@example.com"}}
            self.assertTrue(git_author.fix_head(tmp, cfg))
            self.assertEqual(git_author.identity_line(tmp), "Ada Lovelace <ada@example.com> / Ada Lovelace <ada@example.com>")
            body = subprocess.run(
                ["git", "log", "-1", "--format=%B"], cwd=tmp, check=True, capture_output=True, text=True,
            ).stdout
            self.assertNotIn("cursoragent@cursor.com", body)
            self.assertIn("note", body)
            self.assertFalse(git_author.fix_head(tmp, cfg))
            self.assertEqual(git_author.main(["check", "--project", tmp]), 1)
            write(tmp, "agent-kit.json", json.dumps({
                "git_author": {"name": "Ada Lovelace", "email": "ada@example.com"},
            }))
            self.assertEqual(git_author.main(["check", "--project", tmp]), 0)

    def test_fix_head_keeps_cursor_trailer_when_configured(self):
        with tempfile.TemporaryDirectory() as tmp:
            init_repo(tmp)
            env = os.environ.copy()
            env.update({
                "GIT_AUTHOR_NAME": "Cursor Agent",
                "GIT_AUTHOR_EMAIL": "cursoragent@cursor.com",
                "GIT_COMMITTER_NAME": "Cursor Agent",
                "GIT_COMMITTER_EMAIL": "cursoragent@cursor.com",
            })
            write(tmp, "note.txt", "x\n")
            sh(tmp, "git", "add", "note.txt")
            subprocess.run(
                ["git", "commit", "-m", "note\n\nCo-authored-by: Cursor <cursoragent@cursor.com>"],
                cwd=tmp, check=True, env=env, capture_output=True, text=True,
            )
            cfg = {"git_author": {
                "name": "Ada Lovelace", "email": "ada@example.com", "co_authored_by": True,
            }}
            self.assertTrue(git_author.fix_head(tmp, cfg))
            body = subprocess.run(
                ["git", "log", "-1", "--format=%B"], cwd=tmp, check=True, capture_output=True, text=True,
            ).stdout
            self.assertIn("Co-authored-by: Cursor <cursoragent@cursor.com>", body)
            self.assertTrue(git_author.tip_ok(tmp, cfg))

    def test_worktree_create_applies_author(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "proj")
            os.makedirs(repo)
            init_repo(repo)
            path = worktree.create("agent/1-1-demo", cwd=repo)
            self.assertEqual(
                subprocess.run(["git", "config", "--get", "user.email"], cwd=repo, check=True,
                               capture_output=True, text=True).stdout.strip(),
                git_author.FALLBACK_EMAIL,
            )
            worktree.remove(path, cwd=repo)
            write(repo, "agent-kit.json", json.dumps({
                "git_author": {"name": "Ada Lovelace", "email": "ada@example.com"},
            }))
            worktree.create("agent/1-2-demo", cwd=repo)
            self.assertEqual(
                subprocess.run(["git", "config", "--get", "user.name"], cwd=repo, check=True,
                               capture_output=True, text=True).stdout.strip(),
                "Ada Lovelace",
            )


if __name__ == "__main__":
    unittest.main()
