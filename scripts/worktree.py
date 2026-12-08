#!/usr/bin/env python3
"""Create, list, or remove git worktrees for parallel task branches.

`create` sets the repo-local git author from agent-kit.json (see git_author.py)
so the first commit in the worktree uses that identity.

Usage:
  worktree.py create BRANCH [--path DIR] [--base BRANCH]
  worktree.py remove PATH [--force]
  worktree.py list

--base defaults to agent-kit.json `base_branch` when that file exists, else main.
"""
import argparse
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import git_author  # noqa: E402
import stack as stacklib  # noqa: E402


def git(*args, cwd=None):
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip())
    return result.stdout


def repo_root(cwd=None):
    return git("rev-parse", "--show-toplevel", cwd=cwd).strip()


def default_path(branch, cwd=None):
    root = repo_root(cwd)
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", branch).strip("-")
    return os.path.join(os.path.dirname(root), f"{os.path.basename(root)}-worktrees", slug)


def branch_exists(branch, cwd=None):
    try:
        git("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", cwd=cwd)
        return True
    except RuntimeError:
        return False


def create(branch, path=None, base="main", cwd=None):
    path = path or default_path(branch, cwd)
    if branch_exists(branch, cwd):
        git("worktree", "add", path, branch, cwd=cwd)
    else:
        git("worktree", "add", "-b", branch, path, base, cwd=cwd)
    root = repo_root(cwd)
    git_author.apply(root, git_author.load_config(root))
    return path


def remove(path, force=False, cwd=None):
    args = ["worktree", "remove", path]
    if force:
        args.append("--force")
    git(*args, cwd=cwd)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create")
    c.add_argument("branch")
    c.add_argument("--path")
    c.add_argument("--base", default=None, help="base branch (default: agent-kit.json or main)")
    r = sub.add_parser("remove")
    r.add_argument("path")
    r.add_argument("--force", action="store_true")
    sub.add_parser("list")
    args = ap.parse_args(argv)

    try:
        if args.cmd == "create":
            base = args.base or stacklib.read_base_branch(os.getcwd())
            print(create(args.branch, args.path, base))
        elif args.cmd == "remove":
            remove(args.path, args.force)
        else:
            print(git("worktree", "list"), end="")
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
