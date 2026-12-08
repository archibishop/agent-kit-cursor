"""Orchestrator configuration.

Precedence, lowest to highest: built-in defaults, ``<project>/agent-kit.json``
when that file exists, the ``--config`` file, then CLI overrides.

git_author name and email default to empty. scripts/git_author.py treats empty
or placeholder values as unconfigured and uses its fallback identity.
"""
import copy
import json
import os

DEFAULTS = {
    "base_branch": "main",
    "local_mode": False,
    "stack": None,
    "package_manager": None,
    "commands": {
        "test": None,
        "e2e": None,
        "lint": None,
        "format": None,
        "typecheck": None,
        "build": None,
        "migrate": None,
    },
    "label": "agent-ready",
    "pr_label": "agent-pr-open",
    "bug_label": "bug",
    "plans_dir": "docs/plans",
    "briefs_dir": "docs/briefs",
    "state_dir": ".agent-kit",
    "branch_prefixes": ["agent/", "cursor/"],
    "wave_size": 4,
    "max_waves": 10,
    "max_attempts": 2,
    "max_prs_per_day": 12,
    "cleanup_worktrees": True,
    "modes": {
        "planner": "local",
        "architect": "local",
        "coder": "local",
        "verifier": "local",
    },
    "agent": {
        "cli": "auto",
        "command": None,
        "timeout_s": 1800,
        "models": {"planner": None, "architect": None, "coder": None, "verifier": None},
    },
    "cloud": {
        "api_base": "https://api.cursor.com",
        "api_key_env": "CURSOR_API_KEY",
        "repo_url": None,
        "poll_s": 10,
        "timeout_s": 3600,
        "models": {"planner": None, "architect": None, "coder": None, "verifier": None},
    },
    "git_author": {"name": "", "email": "", "co_authored_by": False},
}


def merge(base, override):
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge(out[key], value)
        else:
            out[key] = value
    return out


def _read_json(path):
    with open(path) as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return data


def load(project, config_path=None, overrides=None):
    """Merge defaults, the target repo's agent-kit.json, ``config_path``, then ``overrides``."""
    cfg = copy.deepcopy(DEFAULTS)
    target = os.path.join(project, "agent-kit.json")
    if os.path.isfile(target):
        cfg = merge(cfg, _read_json(target))
    if config_path:
        cfg = merge(cfg, _read_json(config_path))
    if overrides:
        cfg = merge(cfg, overrides)
    for role, mode in cfg["modes"].items():
        if mode not in ("local", "cloud"):
            raise ValueError(f"modes.{role} must be 'local' or 'cloud', got {mode!r}")
    return cfg
