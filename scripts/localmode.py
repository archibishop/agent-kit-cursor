"""Paths and git excludes for orchestrator local mode.

Local mode keeps state, plans, briefs, the context store, and worktrees under
``$AGENT_KIT_HOME/<repo-slug>/`` (default ``~/.agent-kit/<repo-slug>/``). The
target repo is not modified except for ``.git/info/exclude``, which git never
commits and which every worktree shares.
"""
import json
import os
import re
import subprocess

MARKER = "# agent-kit local mode"


def kit_home():
    raw = os.environ.get("AGENT_KIT_HOME", "").strip()
    if not raw:
        raw = os.path.join("~", ".agent-kit")
    return os.path.abspath(os.path.expanduser(raw))


def _git(project, *args):
    try:
        result = subprocess.run(
            ["git", "-C", project, *args], capture_output=True, text=True,
        )
    except OSError:
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def git_root(project):
    root = _git(project, "rev-parse", "--show-toplevel")
    return root or os.path.abspath(project)


def sanitize_slug(value):
    value = (value or "").strip().replace("\\", "/").strip("/")
    value = value.replace("/", "-")
    value = re.sub(r"[^A-Za-z0-9._-]+", "-", value)
    value = re.sub(r"-{2,}", "-", value).strip("-._")
    if not value or value in {".", ".."}:
        return "repo"
    return value


def slug_from_remote(url):
    """Turn an origin URL into a single filesystem-safe path component."""
    url = (url or "").strip().rstrip("/")
    if not url:
        return ""
    if url.endswith(".git"):
        url = url[:-4]
    scp = re.match(r"[\w.+-]+@[\w.-]+:(?P<path>.+)$", url)
    if scp:
        return sanitize_slug(scp.group("path"))
    web = re.match(r"^[a-z][a-z0-9+.-]*://[^/]+/(?P<path>.+)$", url, re.I)
    if web:
        return sanitize_slug(web.group("path"))
    if url.startswith("/") or url.startswith("."):
        return sanitize_slug(os.path.basename(url))
    return sanitize_slug(url)


def repo_slug(project):
    """Slug from ``origin``, or the folder name when the repo has no origin."""
    project = os.path.abspath(project)
    url = _git(project, "remote", "get-url", "origin") or ""
    slug = slug_from_remote(url)
    if not slug:
        slug = sanitize_slug(os.path.basename(project.rstrip(os.sep)))
    return slug or "repo"


def read_json(path):
    if not path or not os.path.isfile(path):
        return {}
    try:
        with open(path) as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def merged_file_config(project, config_path=None):
    """Target ``agent-kit.json``, then an external config file."""
    root = git_root(project)
    cfg = read_json(os.path.join(root, "agent-kit.json"))
    extra = read_json(config_path) if config_path else {}
    out = dict(cfg)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            child = dict(out[key])
            child.update(value)
            out[key] = child
        else:
            out[key] = value
    return out


def layout(project, cfg=None):
    """Absolute locations for state, plans, briefs, worktrees, and the ctx store.

    When ``local_mode`` is false, paths stay inside the project (the installed
    layout). ``ctx_state`` is None in that case so ctx.py keeps its defaults.
    """
    cfg = cfg or {}
    project = os.path.abspath(project)
    plans_rel = cfg.get("plans_dir") or "docs/plans"
    briefs_rel = cfg.get("briefs_dir") or "docs/briefs"
    state_rel = cfg.get("state_dir") or ".agent-kit"
    if not cfg.get("local_mode"):
        return {
            "local": False,
            "slug": None,
            "home": None,
            "state": os.path.join(project, state_rel),
            "plans": os.path.join(project, plans_rel),
            "briefs": os.path.join(project, briefs_rel),
            "worktrees": None,
            "ctx_state": None,
        }
    slug = repo_slug(project)
    home = os.path.join(kit_home(), slug)
    return {
        "local": True,
        "slug": slug,
        "home": home,
        "state": home,
        "plans": os.path.join(home, "plans"),
        "briefs": os.path.join(home, "briefs"),
        "worktrees": os.path.join(home, "worktrees"),
        "ctx_state": home,
    }


def branch_dirname(branch):
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", branch or "").strip("-")
    return slug or "task"


def worktree_path(project, cfg, branch):
    """Directory for ``git worktree add`` in local mode, or None otherwise."""
    paths = layout(project, cfg)
    if not paths["worktrees"]:
        return None
    os.makedirs(paths["worktrees"], exist_ok=True)
    return os.path.join(paths["worktrees"], branch_dirname(branch))


def exclude_patterns(cfg=None):
    """Patterns appended to ``.git/info/exclude``. Order is stable."""
    cfg = cfg or {}
    patterns = []

    def add(pattern):
        if pattern and pattern not in patterns:
            patterns.append(pattern)

    state = (cfg.get("state_dir") or ".agent-kit").replace("\\", "/").strip("/")
    add(".agent-kit/")
    if state and state != ".agent-kit":
        add(state + "/")
    plans = (cfg.get("plans_dir") or "docs/plans").replace("\\", "/").strip("/")
    add((plans + "/") if plans else "docs/plans/")
    add("agent-kit.json")
    return patterns


def exclude_file(project):
    """Absolute path of the shared ``info/exclude`` (common git dir, not a worktree)."""
    result = subprocess.run(
        ["git", "rev-parse", "--git-path", "info/exclude"],
        cwd=project, capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout or "git rev-parse failed").strip())
    path = result.stdout.strip()
    if not os.path.isabs(path):
        path = os.path.join(os.path.abspath(project), path)
    return os.path.normpath(path)


def ensure_exclude(project, patterns):
    """Append ``patterns`` to ``.git/info/exclude``. A second call changes nothing."""
    path = exclude_file(project)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    existing = ""
    if os.path.isfile(path):
        with open(path) as fh:
            existing = fh.read()
    present = {line.strip() for line in existing.splitlines() if line.strip()}
    missing = [pattern for pattern in patterns if pattern not in present]
    if not missing:
        return path
    block = []
    if MARKER not in present:
        block.append(MARKER)
    block.extend(missing)
    text = "\n".join(block) + "\n"
    if existing and not existing.endswith("\n\n"):
        text = "\n" + text
    with open(path, "a") as fh:
        fh.write(text)
    return path
