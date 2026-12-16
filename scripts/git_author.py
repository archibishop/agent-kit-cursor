#!/usr/bin/env python3
"""Resolve and apply the git author agents must commit as.

Reads `git_author` from <project>/agent-kit.json. Empty or placeholder
name/email fall back to the kit owner's GitHub noreply identity, so an
unconfigured project still attributes commits to a real profile. Author and
committer are always that identity. A Cursor Co-authored-by trailer is kept
only when git_author.co_authored_by is true.

`GIT_AUTHOR_*` and `GIT_COMMITTER_*` override git config, so `apply` sets the
repo-local config and `env` prints the matching exports.

Usage:
  git_author.py apply [--project DIR]
  git_author.py show [--project DIR]
  git_author.py env [--project DIR] [--github-env]
  git_author.py check [--project DIR]
  git_author.py fix [--project DIR]
"""
import argparse
import json
import os
import re
import shlex
import subprocess
import sys

# Shown in the installer template. Both must be replaced; either one still
# looking like this means the project has not chosen an author.
PLACEHOLDER_NAME = "Your Name"
PLACEHOLDER_EMAIL = "ID+username@users.noreply.github.com"

FALLBACK_NAME = "Wagubi Brian"
FALLBACK_EMAIL = "36948493+archibishop@users.noreply.github.com"

_PLACEHOLDER_NAMES = {"", "your name", "your name here"}
_PLACEHOLDER_EMAILS = {
    "",
    "id+username@users.noreply.github.com",
    "you@users.noreply.github.com",
    "you@example.com",
}

_CURSOR_TRAILER = re.compile(
    r"^Co-authored-by:\s*(?:Cursor(?: Agent)?\s*<[^>]*>|[^<]*<cursoragent@cursor\.com>)\s*$",
    re.IGNORECASE,
)


def _as_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().casefold() in {"1", "true", "yes", "on"}
    return bool(value)


def _single_line(value, label):
    if "\n" in value or "\r" in value:
        raise RuntimeError(f"git_author {label} must be a single line")
    return value


def load_config(project):
    path = os.path.join(project or ".", "agent-kit.json")
    if not os.path.isfile(path):
        return {}
    with open(path) as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise RuntimeError(f"{path} must be a JSON object")
    return data


def resolve(cfg):
    """Return name, email, and co_authored_by for a full config dict.

    A project is configured only when both name and email are set and neither
    is still a placeholder. Otherwise both fields are the fallback identity.
    co_authored_by is read even when the name falls back.
    """
    raw = {}
    if isinstance(cfg, dict):
        candidate = cfg.get("git_author")
        raw = candidate if isinstance(candidate, dict) else {}
    name = str(raw.get("name") or "").strip()
    email = str(raw.get("email") or "").strip()
    if name.casefold() in _PLACEHOLDER_NAMES or email.casefold() in _PLACEHOLDER_EMAILS:
        name, email = FALLBACK_NAME, FALLBACK_EMAIL
    return {
        "name": _single_line(name, "name"),
        "email": _single_line(email, "email"),
        "co_authored_by": _as_bool(raw.get("co_authored_by", False)),
    }


def coauthor_instruction(cfg):
    if resolve(cfg)["co_authored_by"]:
        return "git_author.co_authored_by is true, so a Co-authored-by trailer for Cursor is allowed."
    return "Do not add a Co-authored-by trailer for Cursor."


def expected_line(cfg):
    author = resolve(cfg)
    ident = f"{author['name']} <{author['email']}>"
    return f"{ident} / {ident}"


def _pairs(cfg):
    author = resolve(cfg)
    return [
        ("GIT_AUTHOR_NAME", author["name"]),
        ("GIT_AUTHOR_EMAIL", author["email"]),
        ("GIT_COMMITTER_NAME", author["name"]),
        ("GIT_COMMITTER_EMAIL", author["email"]),
    ]


def commit_env(cfg, base=None):
    """Environment for git commits. Overrides any Cursor Agent variables."""
    env = dict(os.environ if base is None else base)
    env.update(_pairs(cfg))
    return env


def shell_exports(cfg):
    return "".join(f"export {key}={shlex.quote(value)}\n" for key, value in _pairs(cfg))


def github_env(cfg):
    return "".join(f"{key}={value}\n" for key, value in _pairs(cfg))


def git(cwd, *args, env=None, input=None):
    result = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, env=env, input=input,
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout or "git failed").strip())
    return result.stdout


def apply(cwd, cfg=None):
    """Set repo-local user.name and user.email. Returns the resolved author."""
    if cfg is None:
        cfg = load_config(cwd)
    author = resolve(cfg)
    git(cwd, "config", "--local", "user.name", author["name"])
    git(cwd, "config", "--local", "user.email", author["email"])
    return author


def strip_cursor_trailer(message):
    lines = message.splitlines()
    kept = [line for line in lines if not _CURSOR_TRAILER.match(line.strip())]
    if len(kept) == len(lines):
        return message
    while kept and kept[-1] == "":
        kept.pop()
    return "\n".join(kept) + "\n"


def head_parts(cwd):
    parts = git(cwd, "log", "-1", "--format=%an%n%ae%n%cn%n%ce").splitlines()
    if len(parts) < 4:
        raise RuntimeError("could not read the HEAD author and committer")
    return parts[0], parts[1], parts[2], parts[3]


def identity_line(cwd):
    name, email, cname, cemail = head_parts(cwd)
    return f"{name} <{email}> / {cname} <{cemail}>"


def head_sha(cwd):
    return git(cwd, "rev-parse", "HEAD").strip()


def remote_sha(cwd, branch):
    result = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}"],
        cwd=cwd, capture_output=True, text=True,
    )
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def _message(cwd):
    return git(cwd, "log", "-1", "--format=%B")


def tip_ok(cwd, cfg):
    author = resolve(cfg)
    name, email, cname, cemail = head_parts(cwd)
    expected = (author["name"], author["email"], author["name"], author["email"])
    if (name, email, cname, cemail) != expected:
        return False
    if author["co_authored_by"]:
        return True
    message = _message(cwd)
    return strip_cursor_trailer(message) == message


def fix_head(cwd, cfg=None):
    """Amend HEAD so author, committer, and Cursor trailers match the config.

    Uses `git commit --amend --reset-author`. Returns True when HEAD changed.
    Does not push.
    """
    if cfg is None:
        cfg = load_config(cwd)
    author = apply(cwd, cfg)
    env = commit_env(cfg)
    name, email, cname, cemail = head_parts(cwd)
    message = _message(cwd)
    new_message = message if author["co_authored_by"] else strip_cursor_trailer(message)
    identity_ok = (name, email, cname, cemail) == (
        author["name"], author["email"], author["name"], author["email"],
    )
    if identity_ok and new_message == message:
        return False
    if new_message != message:
        git(cwd, "commit", "--amend", "--reset-author", "--file", "-", env=env, input=new_message)
    else:
        git(cwd, "commit", "--amend", "--reset-author", "--no-edit", env=env)
    return True


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("apply", "show", "env", "check", "fix"):
        parser = sub.add_parser(name)
        parser.add_argument("--project", default=".")
        if name == "env":
            parser.add_argument("--github-env", action="store_true",
                                help="print KEY=VALUE lines for $GITHUB_ENV")
    args = ap.parse_args(argv)
    try:
        cfg = load_config(args.project)
        if args.cmd == "apply":
            author = apply(args.project, cfg)
            print(f"{author['name']} <{author['email']}>")
        elif args.cmd == "show":
            author = resolve(cfg)
            print(f"{author['name']} <{author['email']}>")
            print(f"co_authored_by={'true' if author['co_authored_by'] else 'false'}")
        elif args.cmd == "env":
            sys.stdout.write(github_env(cfg) if args.github_env else shell_exports(cfg))
        elif args.cmd == "check":
            print(identity_line(args.project))
            if not tip_ok(args.project, cfg):
                print(f"expected {expected_line(cfg)}", file=sys.stderr)
                return 1
        else:
            fix_head(args.project, cfg)
            print(identity_line(args.project))
    except (RuntimeError, OSError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
