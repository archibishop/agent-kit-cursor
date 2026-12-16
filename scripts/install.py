#!/usr/bin/env python3
"""Install the kit into a target project.

Copies agents, skills, and rules into the project's .cursor/ directory, adds a
thin AGENTS.md (if missing), docs/plans/, an agent-kit.json pointing at this kit
(with git_author placeholders), and a .gitignore entry for .agent-kit/. With
--with-workflows it also installs the scheduled GitHub Actions workflow.
Existing files are left alone unless --force is given.

Usage: install.py TARGET_DIR [--project NAME] [--force] [--with-workflows]
"""
import argparse
import json
import os
import shutil
import sys

import git_author

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def copy_tree(src, dst, force, report):
    for dirpath, _, files in os.walk(src):
        rel = os.path.relpath(dirpath, src)
        for name in files:
            target = os.path.normpath(os.path.join(dst, rel, name))
            if os.path.exists(target) and not force:
                report.append(("skipped", target))
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copy2(os.path.join(dirpath, name), target)
            report.append(("wrote", target))


def install(target, project=None, force=False, with_workflows=False):
    report = []
    project = project or os.path.basename(os.path.abspath(target))
    cursor = os.path.join(target, ".cursor")
    copy_tree(os.path.join(KIT, "agents"), os.path.join(cursor, "agents"), force, report)
    copy_tree(os.path.join(KIT, "skills"), os.path.join(cursor, "skills"), force, report)
    copy_tree(os.path.join(KIT, "rules"), os.path.join(cursor, "rules"), force, report)

    agents_md = os.path.join(target, "AGENTS.md")
    if os.path.exists(agents_md) and not force:
        report.append(("skipped", agents_md))
    else:
        with open(os.path.join(KIT, "templates", "AGENTS.md.template")) as fh:
            content = fh.read().replace("{{project}}", project).replace("{{kit}}", KIT)
        with open(agents_md, "w") as fh:
            fh.write(content)
        report.append(("wrote", agents_md))

    config = os.path.join(target, "agent-kit.json")
    if os.path.exists(config) and not force:
        report.append(("skipped", config))
    else:
        with open(config, "w") as fh:
            json.dump({
                "kit_path": KIT,
                "base_branch": "main",
                "git_author": {
                    "name": git_author.PLACEHOLDER_NAME,
                    "email": git_author.PLACEHOLDER_EMAIL,
                    "co_authored_by": False,
                },
            }, fh, indent=2)
            fh.write("\n")
        report.append(("wrote", config))

    gitignore = os.path.join(target, ".gitignore")
    existing = open(gitignore).read() if os.path.exists(gitignore) else ""
    if ".agent-kit/" not in existing.splitlines():
        with open(gitignore, "a") as fh:
            fh.write(("\n" if existing and not existing.endswith("\n") else "") + ".agent-kit/\n*-worktrees/\n")
        report.append(("wrote", gitignore))

    if with_workflows:
        copy_tree(os.path.join(KIT, "templates", "workflows"),
                  os.path.join(target, ".github", "workflows"), force, report)

    plans = os.path.join(target, "docs", "plans")
    os.makedirs(plans, exist_ok=True)
    keep = os.path.join(plans, ".gitkeep")
    if not os.path.exists(keep):
        open(keep, "w").close()
        report.append(("wrote", keep))
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("target")
    ap.add_argument("--project")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--with-workflows", action="store_true")
    args = ap.parse_args(argv)
    if not os.path.isdir(args.target):
        print(f"error: {args.target} is not a directory", file=sys.stderr)
        return 1
    for status, path in install(args.target, args.project, args.force, args.with_workflows):
        print(f"{status:8} {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
