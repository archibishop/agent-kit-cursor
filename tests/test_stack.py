import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import install  # noqa: E402
import stack  # noqa: E402
import worktree  # noqa: E402


def copy_fixture(name):
    dest = tempfile.mkdtemp()
    target = os.path.join(dest, "app")
    shutil.copytree(os.path.join(FIXTURES, name), target)
    return dest, target


def write(root, rel, content):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(content)


def sh(cwd, *args):
    subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True)


class DetectCommands(unittest.TestCase):
    def assert_project(self, fixture, stack_name, manager, commands, install_cmd):
        _root, target = copy_fixture(fixture)
        self.addCleanup(shutil.rmtree, _root)
        resolved = stack.resolve(target)
        self.assertEqual(resolved["stack"], stack_name)
        self.assertEqual(resolved["package_manager"], manager)
        self.assertEqual(resolved["commands"], commands)
        self.assertEqual(resolved["install"], install_cmd)
        self.assertEqual(resolved["base_branch"], "main")
        return resolved

    def test_django_defaults(self):
        resolved = self.assert_project(
            "django", "django", None,
            {
                "test": "python manage.py test",
                "e2e": "",
                "lint": "ruff check .",
                "format": "black --check .",
                "typecheck": "",
                "build": "",
                "migrate": "python manage.py makemigrations --check",
            },
            "pip install -r requirements.txt",
        )
        self.assertIn("Django TestCase", resolved["testing_notes"])
        self.assertIn("pytest", resolved["testing_notes"])

    def test_django_pytest_prefers_pytest_and_ruff_over_flake8(self):
        self.assert_project(
            "django-pytest", "django", None,
            {
                "test": "pytest",
                "e2e": "",
                "lint": "ruff check .",
                "format": "ruff format --check .",
                "typecheck": "",
                "build": "",
                "migrate": "python manage.py makemigrations --check",
            },
            "pip install -r requirements.txt",
        )

    def test_django_flake8_and_black_when_ruff_is_absent(self):
        self.assert_project(
            "django-flake8", "django", None,
            {
                "test": "python manage.py test",
                "e2e": "",
                "lint": "flake8",
                "format": "black --check .",
                "typecheck": "",
                "build": "",
                "migrate": "python manage.py makemigrations --check",
            },
            "pip install -r requirements.txt",
        )

    def test_python_manifest_without_django(self):
        resolved = self.assert_project(
            "python-lib", "python", None,
            {
                "test": "pytest",
                "e2e": "",
                "lint": "ruff check .",
                "format": "ruff format --check .",
                "typecheck": "",
                "build": "",
                "migrate": "",
            },
            "pip install -e .",
        )
        self.assertIn("pytest", resolved["testing_notes"])

    def test_requirements_txt_with_django_and_no_manage_py(self):
        with tempfile.TemporaryDirectory() as tmp:
            write(tmp, "requirements.txt", "Django>=4.2\n")
            self.assertEqual(stack.detect_stack(tmp), "django")
            commands = stack.resolve(tmp)["commands"]
            self.assertEqual(commands["test"], "pytest")
            self.assertEqual(commands["migrate"], "")

    def test_plain_node_npm(self):
        resolved = self.assert_project(
            "node", "node", "npm",
            {
                "test": "npm test",
                "e2e": "",
                "lint": "npm run lint",
                "format": "npm run format",
                "typecheck": "",
                "build": "npm run build",
                "migrate": "",
            },
            "npm ci",
        )
        self.assertIn("Jest", resolved["testing_notes"])

    def test_plain_node_pnpm(self):
        self.assert_project(
            "node-pnpm", "node", "pnpm",
            {
                "test": "pnpm test",
                "e2e": "",
                "lint": "pnpm lint",
                "format": "pnpm format",
                "typecheck": "",
                "build": "pnpm build",
                "migrate": "",
            },
            "pnpm install --frozen-lockfile",
        )

    def test_nestjs_npm_matches_package_scripts(self):
        resolved = self.assert_project(
            "nestjs", "nestjs", "npm",
            {
                "test": "npm test",
                "e2e": "npm run test:e2e",
                "lint": "npm run lint:check",
                "format": "npm run format:check",
                "typecheck": "npm run typecheck",
                "build": "npm run build",
                "migrate": "",
            },
            "npm ci",
        )
        self.assertIn("*.spec.ts", resolved["testing_notes"])
        self.assertIn("test/*.e2e-spec.ts", resolved["testing_notes"])
        self.assertIn("Supertest", resolved["testing_notes"])
        self.assertIn("src/**/*.spec.ts", resolved["layout"])

    def test_nestjs_yarn_from_lockfile(self):
        self.assert_project(
            "nestjs-yarn", "nestjs", "yarn",
            {
                "test": "yarn test",
                "e2e": "yarn test:e2e",
                "lint": "yarn lint:check",
                "format": "yarn format:check",
                "typecheck": "yarn typecheck",
                "build": "yarn build",
                "migrate": "",
            },
            "yarn install --frozen-lockfile",
        )

    def test_manage_py_wins_over_package_json(self):
        root, target = copy_fixture("django")
        self.addCleanup(shutil.rmtree, root)
        write(target, "package.json", json.dumps({
            "dependencies": {"@nestjs/core": "^10.0.0"},
            "scripts": {"test": "jest"},
        }))
        write(target, "package-lock.json", "{}\n")
        self.assertEqual(stack.detect_stack(target), "django")
        self.assertEqual(stack.resolve(target)["commands"]["test"], "python manage.py test")

    def test_package_json_wins_over_pyproject_without_manage_py(self):
        root, target = copy_fixture("python-lib")
        self.addCleanup(shutil.rmtree, root)
        write(target, "package.json", json.dumps({"scripts": {"test": "jest"}}))
        write(target, "package-lock.json", "{}\n")
        self.assertEqual(stack.detect_stack(target), "node")
        self.assertEqual(stack.resolve(target)["commands"]["test"], "npm test")

    def test_config_block_overrides_detection(self):
        root, target = copy_fixture("nestjs")
        self.addCleanup(shutil.rmtree, root)
        write(target, "agent-kit.json", json.dumps({
            "stack": "node",
            "base_branch": "release",
            "commands": {"test": "npm run test:cov"},
        }))
        resolved = stack.resolve(target)
        self.assertEqual(resolved["stack"], "node")
        self.assertEqual(resolved["base_branch"], "release")
        self.assertEqual(resolved["commands"]["test"], "npm run test:cov")
        self.assertEqual(resolved["commands"]["e2e"], "npm run test:e2e")
        self.assertEqual(resolved["commands"]["lint"], "npm run lint:check")

    def test_explicit_flags_override_the_config_block(self):
        root, target = copy_fixture("nestjs")
        self.addCleanup(shutil.rmtree, root)
        write(target, "agent-kit.json", json.dumps({"commands": {"test": "npm run test:cov"}}))
        resolved = stack.resolve(target, stack="django", commands={"lint": "flake8"})
        self.assertEqual(resolved["stack"], "django")
        self.assertEqual(resolved["commands"]["test"], "npm run test:cov")
        self.assertEqual(resolved["commands"]["lint"], "flake8")

    def test_unknown_stack_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(stack.StackError):
                stack.resolve(tmp, stack="rails")


class BaseBranch(unittest.TestCase):
    def test_origin_head_develop(self):
        with tempfile.TemporaryDirectory() as tmp:
            origin = os.path.join(tmp, "origin.git")
            repo = os.path.join(tmp, "repo")
            sh(tmp, "git", "init", "--bare", "-b", "develop", origin)
            os.makedirs(repo)
            sh(repo, "git", "init", "-b", "develop")
            sh(repo, "git", "config", "user.email", "t@example.com")
            sh(repo, "git", "config", "user.name", "t")
            write(repo, "README.md", "hi\n")
            sh(repo, "git", "add", "-A")
            sh(repo, "git", "commit", "-m", "init")
            sh(repo, "git", "remote", "add", "origin", origin)
            sh(repo, "git", "push", "-u", "origin", "develop")
            sh(repo, "git", "remote", "set-head", "origin", "-a")
            self.assertEqual(stack.detect_base_branch(repo), "develop")

    def test_read_base_branch_prefers_config_then_explicit(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(stack.read_base_branch(tmp), "main")
            write(tmp, "agent-kit.json", '{"base_branch": "develop"}\n')
            self.assertEqual(stack.read_base_branch(tmp), "develop")
            self.assertEqual(stack.read_base_branch(tmp, "release"), "release")
            external = os.path.join(tmp, "external.json")
            with open(external, "w") as fh:
                fh.write('{"base_branch": "staging"}\n')
            self.assertEqual(stack.read_base_branch(tmp, config_path=external), "staging")
            self.assertEqual(stack.read_base_branch(tmp, "release", config_path=external), "release")


class InstallStack(unittest.TestCase):
    def test_install_writes_nestjs_commands_and_base_branch(self):
        root, target = copy_fixture("nestjs")
        self.addCleanup(shutil.rmtree, root)
        install.install(target, project="omukozi-backend", base_branch="develop", with_workflows=True)
        with open(os.path.join(target, "agent-kit.json")) as fh:
            cfg = json.load(fh)
        self.assertEqual(cfg["stack"], "nestjs")
        self.assertEqual(cfg["package_manager"], "npm")
        self.assertEqual(cfg["base_branch"], "develop")
        self.assertEqual(cfg["commands"]["test"], "npm test")
        self.assertEqual(cfg["commands"]["e2e"], "npm run test:e2e")
        self.assertEqual(cfg["commands"]["lint"], "npm run lint:check")
        self.assertEqual(cfg["commands"]["format"], "npm run format:check")
        self.assertEqual(cfg["commands"]["typecheck"], "npm run typecheck")
        self.assertEqual(cfg["commands"]["build"], "npm run build")
        with open(os.path.join(target, "AGENTS.md")) as fh:
            agents = fh.read()
        self.assertIn("omukozi-backend", agents)
        self.assertIn("npm test", agents)
        self.assertIn("npm run test:e2e", agents)
        self.assertIn("npm run lint:check", agents)
        self.assertIn("*.spec.ts", agents)
        self.assertIn("test/*.e2e-spec.ts", agents)
        self.assertIn("develop", agents)
        self.assertNotIn("{{", agents)
        with open(os.path.join(target, ".github", "workflows", "agent-kit-daily.yml")) as fh:
            workflow = fh.read()
        self.assertIn("actions/setup-python@v5", workflow)
        self.assertIn("actions/setup-node@v4", workflow)
        self.assertIn("npm ci", workflow)

    def test_cli_flags_override_detection(self):
        root, target = copy_fixture("nestjs")
        self.addCleanup(shutil.rmtree, root)
        code = install.main([
            target, "--stack", "node", "--base-branch", "develop",
            "--package-manager", "yarn", "--test", "npm run test:unit",
        ])
        self.assertEqual(code, 0)
        with open(os.path.join(target, "agent-kit.json")) as fh:
            cfg = json.load(fh)
        self.assertEqual(cfg["stack"], "node")
        self.assertEqual(cfg["base_branch"], "develop")
        self.assertEqual(cfg["package_manager"], "yarn")
        self.assertEqual(cfg["commands"]["test"], "npm run test:unit")
        self.assertEqual(cfg["commands"]["e2e"], "yarn test:e2e")

    def test_force_keeps_commands_block(self):
        root, target = copy_fixture("nestjs")
        self.addCleanup(shutil.rmtree, root)
        install.install(target)
        with open(os.path.join(target, "agent-kit.json")) as fh:
            cfg = json.load(fh)
        cfg["commands"]["test"] = "npm run test:cov"
        with open(os.path.join(target, "agent-kit.json"), "w") as fh:
            json.dump(cfg, fh)
        install.install(target, force=True)
        with open(os.path.join(target, "agent-kit.json")) as fh:
            again = json.load(fh)
        self.assertEqual(again["commands"]["test"], "npm run test:cov")
        self.assertEqual(again["commands"]["e2e"], "npm run test:e2e")
        self.assertEqual(again["stack"], "nestjs")


class KitSource(unittest.TestCase):
    def test_github_archive_urls(self):
        urls = install.github_archive_urls("https://github.com/archibishop/agent-kit-cursor.git")
        self.assertEqual(
            urls[0],
            "https://github.com/archibishop/agent-kit-cursor/archive/refs/heads/main.tar.gz",
        )
        ssh = install.github_archive_urls("git@github.com:acme/kit.git")
        self.assertEqual(ssh[0], "https://github.com/acme/kit/archive/refs/heads/main.tar.gz")
        self.assertEqual(install.github_archive_urls("https://example.com/kit.git"), [])

    def _archive(self, path):
        with tarfile.open(path, "w:gz") as tar:
            for name in ("agents", "skills", "rules", "templates"):
                tar.add(os.path.join(ROOT, name), arcname=f"agent-kit-main/{name}")

    def test_install_from_archive(self):
        root, target = copy_fixture("nestjs")
        self.addCleanup(shutil.rmtree, root)
        archive = os.path.join(root, "kit.tar.gz")
        self._archive(archive)
        install.install(target, kit_source=archive, project="from-archive")
        with open(os.path.join(target, "agent-kit.json")) as fh:
            cfg = json.load(fh)
        self.assertEqual(cfg["kit_path"], os.path.abspath(archive))
        self.assertEqual(cfg["kit_source"], os.path.abspath(archive))
        self.assertEqual(cfg["stack"], "nestjs")
        self.assertEqual(cfg["commands"]["test"], "npm test")
        with open(os.path.join(target, "AGENTS.md")) as fh:
            agents = fh.read()
        self.assertIn(os.path.abspath(archive), agents)
        self.assertIn("python3 .agent-kit-src/scripts/ctx.py", agents)
        self.assertTrue(os.path.isfile(os.path.join(target, ".cursor", "agents", "planner.md")))

    def test_install_from_git_url(self):
        root, target = copy_fixture("django")
        self.addCleanup(shutil.rmtree, root)
        source = os.path.join(root, "kit")
        os.makedirs(source)
        for name in ("agents", "skills", "rules", "templates"):
            shutil.copytree(os.path.join(ROOT, name), os.path.join(source, name))
        sh(source, "git", "init", "-b", "main")
        sh(source, "git", "config", "user.email", "t@example.com")
        sh(source, "git", "config", "user.name", "t")
        sh(source, "git", "add", "-A")
        sh(source, "git", "commit", "-m", "kit")
        url = "file://" + source
        install.install(target, kit_source=url, project="from-git")
        with open(os.path.join(target, "agent-kit.json")) as fh:
            cfg = json.load(fh)
        self.assertEqual(cfg["kit_path"], url)
        self.assertEqual(cfg["kit_source"], url)
        self.assertEqual(cfg["stack"], "django")
        self.assertEqual(cfg["commands"]["test"], "python manage.py test")
        self.assertEqual(cfg["commands"]["migrate"], "python manage.py makemigrations --check")
        with open(os.path.join(target, "AGENTS.md")) as fh:
            agents = fh.read()
        self.assertIn(url, agents)
        self.assertIn("python3 .agent-kit-src/scripts/ctx.py", agents)
        self.assertIn("Django TestCase", agents)

    def test_missing_kit_source_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            code = install.main([tmp, "--kit-source", os.path.join(tmp, "missing.tar.gz")])
            self.assertEqual(code, 1)

    def test_daily_workflow_is_stack_aware(self):
        with open(os.path.join(ROOT, "templates", "workflows", "agent-kit-daily.yml")) as fh:
            text = fh.read()
        self.assertIn("actions/setup-python@v5", text)
        self.assertIn("actions/setup-node@v4", text)
        self.assertIn("npm ci", text)
        self.assertIn("pnpm install --frozen-lockfile", text)
        self.assertIn("yarn install --frozen-lockfile", text)
        self.assertIn("python3 .agent-kit-src/orchestrator/run.py", text)


class WorktreeBase(unittest.TestCase):
    def test_create_uses_configured_base_branch(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "proj")
            os.makedirs(repo)
            sh(repo, "git", "init", "-b", "main")
            sh(repo, "git", "config", "user.email", "t@example.com")
            sh(repo, "git", "config", "user.name", "t")
            write(repo, "main.txt", "main\n")
            sh(repo, "git", "add", "-A")
            sh(repo, "git", "commit", "-m", "main")
            sh(repo, "git", "checkout", "-b", "develop")
            write(repo, "develop.txt", "develop\n")
            sh(repo, "git", "add", "-A")
            sh(repo, "git", "commit", "-m", "develop")
            sh(repo, "git", "checkout", "main")
            write(repo, "agent-kit.json", '{"base_branch": "develop"}\n')
            previous = os.getcwd()
            os.chdir(repo)
            try:
                code = worktree.main(["create", "agent/from-develop"])
            finally:
                os.chdir(previous)
            self.assertEqual(code, 0)
            work = os.path.join(tmp, "proj-worktrees", "agent-from-develop")
            self.assertTrue(os.path.isfile(os.path.join(work, "develop.txt")))
            self.assertTrue(os.path.isfile(os.path.join(work, "main.txt")))


if __name__ == "__main__":
    unittest.main()
