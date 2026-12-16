"""Detect a target repo's stack and the commands agents should run.

Detection, then an existing agent-kit.json `stack` / `commands` / `base_branch` /
`package_manager` block, then explicit overrides. The first match wins:

- `manage.py`, or a Python manifest that depends on Django → `django`
- `package.json` with `@nestjs/core` → `nestjs` (this wins over a plain
  pyproject/requirements file when there is no `manage.py`)
- other `package.json` → `node`
- `pyproject.toml` or `requirements*.txt` without Django → `python`
- otherwise the stack is unset

Node package manager comes from the lockfile (`pnpm-lock.yaml`, `yarn.lock`,
`package-lock.json`). Django/Python commands fall back to pytest or
`python manage.py test`, ruff or flake8, black, and
`python manage.py makemigrations --check`.
"""
import json
import os
import re
import subprocess

COMMAND_KEYS = ("test", "e2e", "lint", "format", "typecheck", "build", "migrate")
STACKS = ("django", "python", "node", "nestjs")
_STACK_ALIASES = {
    "django": "django",
    "python": "python",
    "py": "python",
    "node": "node",
    "nodejs": "node",
    "nest": "nestjs",
    "nestjs": "nestjs",
}
_NODE_SCRIPTS = {
    "test": ("test",),
    "e2e": ("test:e2e", "test:e2e:ci", "e2e"),
    "lint": ("lint:check", "lint"),
    "format": ("format:check", "format", "prettier:check"),
    "typecheck": ("typecheck", "type-check", "check-types", "tsc"),
    "build": ("build",),
    "migrate": ("migration:run", "migrate", "db:migrate", "prisma:migrate", "typeorm:migration:run"),
}


class StackError(ValueError):
    pass


def normalize_stack(value):
    if value is None or value == "":
        return None
    key = str(value).strip().lower()
    if key not in _STACK_ALIASES:
        raise StackError(f"unknown stack {value!r}; expected django, python, node, or nestjs")
    return _STACK_ALIASES[key]


def read_config(root):
    path = os.path.join(root, "agent-kit.json")
    if not os.path.isfile(path):
        return {}
    try:
        with open(path) as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _manifest_paths(root):
    paths = []
    pyproject = os.path.join(root, "pyproject.toml")
    if os.path.isfile(pyproject):
        paths.append(pyproject)
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return paths
    for name in names:
        if name.startswith("requirements") and name.endswith(".txt"):
            paths.append(os.path.join(root, name))
    req_dir = os.path.join(root, "requirements")
    if os.path.isdir(req_dir):
        for name in sorted(os.listdir(req_dir)):
            if name.endswith(".txt"):
                paths.append(os.path.join(req_dir, name))
    return paths


def _read_text(path):
    try:
        with open(path, errors="ignore") as fh:
            return fh.read()
    except OSError:
        return ""


def _manifest_text(root):
    return "\n".join(_read_text(path) for path in _manifest_paths(root))


def _has_package(text, name):
    return re.search(
        rf"(?i)(^|[^a-z0-9._]){re.escape(name)}([^a-z0-9._]|$)", text or ""
    ) is not None


def _has_tool_table(text, name):
    return re.search(rf"(?im)^\[tool\.{re.escape(name)}(?:\.|\])", text or "") is not None


def _read_package_json(root):
    path = os.path.join(root, "package.json")
    if not os.path.isfile(path):
        return None
    try:
        with open(path) as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _is_nestjs(package):
    if not isinstance(package, dict):
        return False
    for key in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
        deps = package.get(key) or {}
        if isinstance(deps, dict) and "@nestjs/core" in deps:
            return True
    return False


def _package_manager_field(package):
    if not isinstance(package, dict):
        return None
    raw = package.get("packageManager") or ""
    name = str(raw).split("@", 1)[0].strip().lower()
    return name if name in ("npm", "yarn", "pnpm") else None


def detect_package_manager(root, package=None):
    """Pick npm, yarn, or pnpm. A single lockfile wins; otherwise packageManager."""
    if package is None:
        package = _read_package_json(root)
    locks = []
    if os.path.isfile(os.path.join(root, "pnpm-lock.yaml")):
        locks.append("pnpm")
    if os.path.isfile(os.path.join(root, "yarn.lock")):
        locks.append("yarn")
    if os.path.isfile(os.path.join(root, "package-lock.json")) or os.path.isfile(
        os.path.join(root, "npm-shrinkwrap.json")
    ):
        locks.append("npm")
    field = _package_manager_field(package)
    if len(locks) == 1:
        return locks[0]
    if len(locks) > 1:
        return field if field in locks else locks[0]
    if field:
        return field
    if package is not None:
        return "npm"
    return None


def detect_stack(root):
    manage = os.path.isfile(os.path.join(root, "manage.py"))
    text = _manifest_text(root)
    has_python = manage or bool(_manifest_paths(root))
    django = manage or (has_python and _has_package(text, "django"))
    package = _read_package_json(root)
    if manage or (django and package is None):
        return "django"
    if package is not None:
        return "nestjs" if _is_nestjs(package) else "node"
    if django:
        return "django"
    if has_python:
        return "python"
    return None


def _uses_pytest(root, text):
    if os.path.isfile(os.path.join(root, "pytest.ini")) or os.path.isfile(os.path.join(root, "conftest.py")):
        return True
    lowered = (text or "").lower()
    if "[tool.pytest" in lowered or "pytest.ini_options" in lowered:
        return True
    if _has_package(text, "pytest"):
        return True
    for name in ("setup.cfg", "tox.ini"):
        cfg = _read_text(os.path.join(root, name)).lower()
        if "[pytest]" in cfg or "[tool:pytest]" in cfg:
            return True
    return False


def _script_command(manager, script):
    if manager == "yarn":
        return f"yarn {script}"
    if manager == "pnpm":
        return f"pnpm {script}"
    if script == "test":
        return "npm test"
    return f"npm run {script}"


def node_commands(package, manager):
    scripts = {}
    if isinstance(package, dict) and isinstance(package.get("scripts"), dict):
        scripts = package["scripts"]
    manager = manager or "npm"
    commands = {}
    for key, names in _NODE_SCRIPTS.items():
        chosen = next((name for name in names if name in scripts), None)
        commands[key] = _script_command(manager, chosen) if chosen else ""
    return commands


def python_commands(root):
    text = _manifest_text(root)
    has_manage = os.path.isfile(os.path.join(root, "manage.py"))
    if _uses_pytest(root, text):
        test = "pytest"
    elif has_manage:
        test = "python manage.py test"
    else:
        test = "pytest"
    has_ruff = _has_package(text, "ruff") or _has_tool_table(text, "ruff")
    has_black = _has_package(text, "black") or _has_tool_table(text, "black")
    if has_ruff:
        lint = "ruff check ."
    elif _has_package(text, "flake8"):
        lint = "flake8"
    else:
        lint = "ruff check ."
    if has_black:
        fmt = "black --check ."
    elif has_ruff:
        fmt = "ruff format --check ."
    else:
        fmt = "black --check ."
    typecheck = "mypy ." if (_has_package(text, "mypy") or _has_tool_table(text, "mypy")) else ""
    return {
        "test": test,
        "e2e": "",
        "lint": lint,
        "format": fmt,
        "typecheck": typecheck,
        "build": "",
        "migrate": "python manage.py makemigrations --check" if has_manage else "",
    }


def install_command(root, stack, manager):
    if stack in ("node", "nestjs"):
        if manager == "yarn":
            if os.path.isfile(os.path.join(root, "yarn.lock")):
                return "yarn install --frozen-lockfile"
            return "yarn install"
        if manager == "pnpm":
            if os.path.isfile(os.path.join(root, "pnpm-lock.yaml")):
                return "pnpm install --frozen-lockfile"
            return "pnpm install"
        if os.path.isfile(os.path.join(root, "package-lock.json")):
            return "npm ci"
        return "npm install"
    if stack in ("django", "python"):
        if os.path.isfile(os.path.join(root, "requirements.txt")):
            return "pip install -r requirements.txt"
        texts = [path for path in _manifest_paths(root) if path.endswith(".txt")]
        if texts:
            return "pip install -r " + os.path.relpath(texts[0], root)
        if os.path.isfile(os.path.join(root, "pyproject.toml")):
            return "pip install -e ."
    return ""


def layout_notes(stack):
    if stack == "nestjs":
        return "\n".join([
            "- `src/` — NestJS application code",
            "- `src/**/*.spec.ts` — Jest unit tests",
            "- `test/*.e2e-spec.ts` — Jest and Supertest end-to-end tests",
        ])
    if stack == "node":
        return "\n".join([
            "- `src/` — application code",
            "- `*.test.ts` / `*.spec.ts` — Jest tests",
        ])
    if stack == "django":
        return "\n".join([
            "- Django apps — application code (`manage.py` at the repo root)",
            "- `tests/` or `test_*.py` — pytest or Django TestCase",
        ])
    if stack == "python":
        return "\n".join([
            "- `src/` — application code",
            "- `tests/` — pytest modules (`test_*.py`)",
        ])
    return "\n".join([
        "- `src/` — application code",
        "- `tests/` — unit tests",
    ])


def testing_notes(stack):
    django = (
        "Use pytest or Django TestCase. Put tests in `tests/test_*.py` or `test_*.py`. "
        "Prefer pytest when the repo configures it; otherwise `python manage.py test`."
    )
    python = "Use pytest. Put tests in `tests/test_*.py` or `test_*.py`."
    node = "Use Jest. Name unit tests `*.test.ts`, `*.test.js`, or `*.spec.ts`."
    nest = (
        "Use Jest and Supertest. Colocate unit tests as `*.spec.ts`. "
        "Put end-to-end tests in `test/*.e2e-spec.ts`."
    )
    if stack == "django":
        return django
    if stack == "python":
        return python
    if stack == "node":
        return node
    if stack == "nestjs":
        return nest
    return (
        "Set `stack` in agent-kit.json to django, python, node, or nestjs. "
        + " ".join((django, node, nest))
    )


def empty_commands():
    return {key: "" for key in COMMAND_KEYS}


def detect_base_branch(root):
    """Origin's default branch, else main, develop, or master if that branch exists."""
    if not os.path.exists(os.path.join(root, ".git")):
        return "main"

    def git(*args):
        result = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
        return result.returncode, result.stdout.strip()

    code, out = git("symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if code == 0 and out:
        return out.split("/", 1)[-1]
    for name in ("main", "develop", "master"):
        code, _out = git("rev-parse", "--verify", "--quiet", f"refs/heads/{name}")
        if code == 0:
            return name
    return "main"


def _base_branch_in(path):
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path) as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None
    if isinstance(data, dict) and data.get("base_branch"):
        return str(data["base_branch"])
    return None


def read_base_branch(start, explicit=None, config_path=None):
    """CLI ``--base``, else ``--config`` ``base_branch``, else agent-kit.json, else main."""
    if explicit:
        return explicit
    root = start or "."
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=root, capture_output=True, text=True, check=True,
        )
        if result.stdout.strip():
            root = result.stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError, OSError):
        pass
    configured = _base_branch_in(config_path) or read_config(root).get("base_branch")
    if configured:
        return str(configured)
    return "main"


def resolve(root, stack=None, package_manager=None, base_branch=None, commands=None, use_file=True):
    """Detection, then agent-kit.json, then the overrides passed by the caller."""
    root = os.path.abspath(root)
    detected_stack = detect_stack(root)
    package = _read_package_json(root)
    detected_pm = detect_package_manager(root, package)
    file_cfg = read_config(root) if use_file else {}
    file_commands = file_cfg.get("commands") if isinstance(file_cfg.get("commands"), dict) else {}

    chosen_stack = normalize_stack(stack or file_cfg.get("stack") or detected_stack)
    chosen_pm = package_manager or file_cfg.get("package_manager") or detected_pm
    if isinstance(chosen_pm, str):
        chosen_pm = chosen_pm.lower()
    if chosen_stack in ("node", "nestjs"):
        if chosen_pm not in ("npm", "yarn", "pnpm"):
            chosen_pm = detected_pm if detected_pm in ("npm", "yarn", "pnpm") else "npm"
    elif not package_manager and not file_cfg.get("package_manager"):
        chosen_pm = None

    if base_branch:
        base = str(base_branch)
    elif file_cfg.get("base_branch"):
        base = str(file_cfg["base_branch"])
    else:
        base = detect_base_branch(root)

    if chosen_stack in ("node", "nestjs"):
        detected = node_commands(package or {}, chosen_pm)
    elif chosen_stack in ("django", "python"):
        detected = python_commands(root)
    else:
        detected = empty_commands()

    merged = dict(detected)
    for key in COMMAND_KEYS:
        if file_commands.get(key):
            merged[key] = str(file_commands[key])
    for key, value in (commands or {}).items():
        if key in COMMAND_KEYS and value is not None:
            merged[key] = str(value)

    return {
        "stack": chosen_stack,
        "package_manager": chosen_pm,
        "base_branch": base,
        "commands": {key: merged.get(key) or "" for key in COMMAND_KEYS},
        "install": install_command(root, chosen_stack, chosen_pm),
        "testing_notes": testing_notes(chosen_stack),
        "layout": layout_notes(chosen_stack),
    }


def instructions(cfg):
    """Planner-facing description of the target stack. `cfg` is orchestrator config."""
    if not isinstance(cfg, dict):
        cfg = {}
    stack = cfg.get("stack") or "unspecified"
    lines = [
        "Project stack:",
        f"- stack: {stack}",
        f"- base branch: {cfg.get('base_branch') or 'main'}",
        testing_notes(None if stack == "unspecified" else stack),
    ]
    commands = cfg.get("commands") if isinstance(cfg.get("commands"), dict) else {}
    shown = [f"- {key}: {commands[key]}" for key in COMMAND_KEYS if commands.get(key)]
    if shown:
        lines.append("Commands from agent-kit.json (use these in the plan; do not copy an example from another stack):")
        lines.extend(shown)
    else:
        lines.append("No project commands are configured. Detect them from the repo and record them in agent-kit.json.")
    return "\n".join(lines)


def display_command(value):
    return value if value else "(none)"
