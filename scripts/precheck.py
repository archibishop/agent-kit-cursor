#!/usr/bin/env python3
"""Pre-checks before QA. Exit 0 only if all pass; prints only failures.

Usage: precheck.py PLAN.md [--base BRANCH] [--repo .] [--config FILE] [--skip-tests]

PLAN.md may live outside the repo. --base defaults to --config `base_branch`,
else agent-kit.json, else main.
Test files include pytest modules and Jest `*.spec.ts` / `*.e2e-spec.ts`.
"""
import argparse
import fnmatch
import os
import re
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import stack as stacklib  # noqa: E402
from plan import parse_plan  # noqa: E402

SECRET_PATTERNS = [
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{36,}"),
    re.compile(r"sk-[A-Za-z0-9]{32,}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(
        r"""(?i)\b(?:api[_-]?key|secret|token|password)\b\s*[:=]\s*['"][^'"\s]{12,}['"]"""
    ),
]
SKIP_PATTERNS = [
    re.compile(r"@pytest\.mark\.(?:skip|xfail)"),
    re.compile(r"\bpytest\.skip\("),
    re.compile(r"@unittest\.skip"),
    re.compile(r"\b(?:it|test|describe)\.(?:skip|only)\("),
    re.compile(r"\bx(?:it|test|describe)\("),
    re.compile(r"\bf(?:it|test|describe)\("),
]
ASSERT_RE = re.compile(r"\bassert|\bexpect\(|\.should\b|self\.assert\w+\(")
TEST_SUFFIXES = (
    ".spec.ts", ".spec.tsx", ".spec.js", ".spec.jsx", ".spec.mjs",
    ".e2e-spec.ts", ".e2e-spec.tsx", ".e2e-spec.js", ".e2e-spec.jsx",
    ".test.ts", ".test.tsx", ".test.js", ".test.jsx", ".test.mjs",
)


def clear_bytecode(repo):
    """Drop __pycache__ so a same-second rewrite is not hidden by a stale pyc."""
    skip = {".git", "node_modules", ".venv", "venv", ".agent-kit"}
    for dirpath, dirnames, _files in os.walk(repo):
        dirnames[:] = [name for name in dirnames if name not in skip]
        if "__pycache__" in dirnames:
            shutil.rmtree(os.path.join(dirpath, "__pycache__"), ignore_errors=True)
            dirnames.remove("__pycache__")


def run(cmd, cwd):
    result = subprocess.run(
        cmd, shell=isinstance(cmd, str), cwd=cwd, capture_output=True, text=True
    )
    return result.returncode, result.stdout + result.stderr


def git(repo, *args):
    code, out = run(["git", *args], repo)
    if code != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {out.strip()}")
    return out


def is_test_file(path):
    name = os.path.basename(path)
    norm = path.replace("\\", "/")
    return (
        "tests/" in norm
        or "/test/" in norm
        or norm.startswith(("tests/", "test/"))
        or name.startswith("test_")
        or name.endswith(TEST_SUFFIXES)
        or re.search(r"(_test\.|\.test\.|\.spec\.|\.e2e-spec\.)", name) is not None
    )


EXCLUDED = set()


def is_excluded(path):
    return path in EXCLUDED or path.startswith("docs/plans/")


def untracked_files(repo):
    out = git(repo, "ls-files", "--others", "--exclude-standard").splitlines()
    return [p for p in out if not is_excluded(p)]


def changed_files(repo, base):
    tracked = git(repo, "diff", "--name-only", base).splitlines()
    return sorted({p for p in tracked if not is_excluded(p)} | set(untracked_files(repo)))


def diff_size(repo, base):
    total = 0
    for line in git(repo, "diff", "--numstat", base).splitlines():
        added, removed, path = line.split("\t", 2)
        if added != "-" and not is_excluded(path):
            total += int(added) + int(removed)
    for path in untracked_files(repo):
        try:
            with open(os.path.join(repo, path), "rb") as fh:
                total += sum(1 for _ in fh)
        except OSError:
            pass
    return total


def diff_lines(repo, base):
    """Yield (path, sign, line) for every added/removed line vs base."""
    path = None
    for line in git(repo, "diff", "-U0", base).splitlines():
        if line.startswith("+++ b/"):
            path = line[6:]
            if is_excluded(path):
                path = None
        elif line.startswith("--- "):
            continue
        elif path is None:
            continue
        elif line.startswith("+") and not line.startswith("+++"):
            yield path, "+", line[1:]
        elif line.startswith("-") and not line.startswith("---"):
            yield path, "-", line[1:]
    for path in untracked_files(repo):
        try:
            with open(os.path.join(repo, path), errors="ignore") as fh:
                for line in fh:
                    yield path, "+", line.rstrip("\n")
        except OSError:
            pass


def in_scope(path, allowed):
    for pattern in allowed:
        if path == pattern or fnmatch.fnmatch(path, pattern):
            return True
        if pattern.endswith("/") and path.startswith(pattern):
            return True
    return False


def check_plan(plan):
    failures = []
    if not plan.test_command:
        failures.append("plan has no '## Test command'")
    if not plan.sections.get("manual test"):
        failures.append("plan has no '## Manual test' steps")
    if not plan.sections.get("acceptance criteria"):
        failures.append("plan has no '## Acceptance Criteria'")
    if not plan.files_to_change:
        failures.append("plan has no '## Files to change'")
    return failures


def check_scope(plan, files):
    allowed = plan.files_to_change
    outside = [f for f in files if not in_scope(f, allowed)]
    if outside:
        return ["files changed outside plan 'Files to change': " + ", ".join(outside)]
    return []


def check_secrets(lines):
    failures = []
    for path, sign, line in lines:
        if sign != "+":
            continue
        if any(p.search(line) for p in SECRET_PATTERNS):
            failures.append(f"possible secret in {path}: {line.strip()[:60]}...")
    return failures


def check_test_integrity(lines):
    failures = []
    for path, sign, line in lines:
        if not path or not is_test_file(path):
            continue
        if sign == "-" and ASSERT_RE.search(line):
            failures.append(f"assertion removed in {path}: {line.strip()[:80]}")
        if sign == "+" and any(p.search(line) for p in SKIP_PATTERNS):
            failures.append(f"skip/only marker added in {path}: {line.strip()[:80]}")
    return failures


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("plan")
    ap.add_argument("--base", default=None, help="base branch (default: --config, agent-kit.json, or main)")
    ap.add_argument("--repo", default=".")
    ap.add_argument("--config", help="config file whose base_branch overrides agent-kit.json")
    ap.add_argument("--skip-tests", action="store_true")
    args = ap.parse_args(argv)
    if args.config and not os.path.isfile(args.config):
        print(f"config not found: {args.config}", file=sys.stderr)
        return 1
    args.base = stacklib.read_base_branch(args.repo, args.base, config_path=args.config)

    with open(args.plan) as fh:
        plan = parse_plan(fh.read())
    rel_plan = os.path.relpath(os.path.abspath(args.plan), os.path.abspath(args.repo))
    EXCLUDED.add(rel_plan)

    failures = check_plan(plan)
    try:
        files = changed_files(args.repo, args.base)
        size = diff_size(args.repo, args.base)
        lines = list(diff_lines(args.repo, args.base))
    except RuntimeError as exc:
        failures.append(str(exc))
        files, size, lines = [], 0, []

    if not files and not failures:
        failures.append(f"no changes found against {args.base}")
    failures += check_scope(plan, files)
    if size > plan.max_lines:
        failures.append(f"diff is {size} lines, plan max_lines is {plan.max_lines}")
    failures += check_secrets(lines)
    failures += check_test_integrity(lines)

    if not args.skip_tests and plan.test_command:
        clear_bytecode(args.repo)
        code, out = run(plan.test_command, args.repo)
        if code != 0:
            failures.append(f"focused tests failed: {plan.test_command}\n{out.strip()}")

    if failures:
        print("Pre-checks FAILED")
        for f in failures:
            print(f"- {f}")
        return 1
    print("Pre-checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
