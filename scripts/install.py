#!/usr/bin/env python3
"""Install the kit into a target project.

Copies agents, skills, and rules into the project's .cursor/ directory, adds a
thin AGENTS.md (if missing), docs/plans/, an agent-kit.json pointing at this kit
(with stack/commands detection and git_author placeholders), and a .gitignore
entry for .agent-kit/. With --with-workflows it also installs the scheduled
GitHub Actions workflow. Existing files are left alone unless --force is given.

The target stack is detected (Django/Python, Node, or NestJS) and the generated
config records test, e2e, lint, format, typecheck, build, and migrate commands.
Override detection with flags or a stack/commands block already in agent-kit.json.
--kit-source accepts a local directory, a git URL, or a .tar.gz/.tgz/.zip archive
so the recorded kit location can be a URL when the target VM cannot see a local checkout.

Usage:
  install.py TARGET [--project NAME] [--force] [--with-workflows]
            [--stack django|python|node|nestjs] [--base-branch NAME]
            [--package-manager npm|yarn|pnpm]
            [--kit-source PATH|GIT_URL|ARCHIVE]
            [--test CMD] [--e2e CMD] [--lint CMD] [--format CMD]
            [--typecheck CMD] [--build CMD] [--migrate CMD]
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import stack as stacklib  # noqa: E402

import git_author

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ARCHIVE_SUFFIXES = (".tar.gz", ".tgz", ".tar.bz2", ".tar.xz", ".zip")


class KitSourceError(Exception):
    pass


class Checkout:
    def __init__(self, root, kit_path, kit_source=None, cleanup=None):
        self.root = root
        self.kit_path = kit_path
        self.kit_source = kit_source
        self._cleanup = cleanup

    def close(self):
        if self._cleanup:
            self._cleanup()
            self._cleanup = None

    @property
    def scripts_root(self):
        """Path agents should use. A fetched kit is not a stable local directory."""
        if self.kit_source:
            return ".agent-kit-src"
        return self.root


def is_archive_name(name):
    lower = name.lower().split("?", 1)[0].split("#", 1)[0]
    return lower.endswith(ARCHIVE_SUFFIXES)


def is_url(value):
    return value.startswith(("http://", "https://", "git://", "ssh://", "file://", "git@"))


def github_archive_urls(url):
    """Archive fallbacks for a GitHub repo URL. Empty when it is not GitHub."""
    match = re.match(
        r"^(?:https?://github\.com/|git@github\.com:|ssh://git@github\.com/)"
        r"(?P<owner>[^/]+)/(?P<repo>[^/#]+?)(?:\.git)?/?$",
        (url or "").strip(),
    )
    if not match:
        return []
    owner, repo = match.group("owner"), match.group("repo")
    base = f"https://github.com/{owner}/{repo}/archive/refs/heads"
    return [f"{base}/main.tar.gz", f"{base}/master.tar.gz"]


def looks_like_kit(path):
    return os.path.isdir(os.path.join(path, "agents")) and os.path.isdir(os.path.join(path, "templates"))


def find_kit_root(path):
    if looks_like_kit(path):
        return path
    try:
        names = [name for name in os.listdir(path) if not name.startswith(".") and name != "__MACOSX"]
    except OSError:
        names = []
    dirs = [os.path.join(path, name) for name in names if os.path.isdir(os.path.join(path, name))]
    if len(dirs) == 1 and looks_like_kit(dirs[0]):
        return dirs[0]
    raise KitSourceError(f"{path} does not look like an agent kit (missing agents/ and templates/)")


def _safe_tar_members(tf):
    for member in tf.getmembers():
        parts = member.name.split("/")
        if member.name.startswith("/") or ".." in parts:
            continue
        yield member


def extract_archive(archive_path, dest):
    os.makedirs(dest, exist_ok=True)
    lower = archive_path.lower()
    if lower.endswith(".zip"):
        with zipfile.ZipFile(archive_path) as zf:
            for info in zf.infolist():
                parts = info.filename.split("/")
                if info.filename.startswith("/") or ".." in parts:
                    continue
                zf.extract(info, dest)
    else:
        with tarfile.open(archive_path) as tf:
            try:
                tf.extractall(dest, members=_safe_tar_members(tf), filter="data")
            except TypeError:
                tf.extractall(dest, members=_safe_tar_members(tf))
    return find_kit_root(dest)


def _download(url, dest):
    try:
        urllib.request.urlretrieve(url, dest)  # noqa: S310 - kit source is an explicit install input
    except Exception as exc:
        raise KitSourceError(f"could not download {url}: {exc}") from exc


def _clone(url, dest):
    result = subprocess.run(
        ["git", "clone", "--depth", "1", url, dest],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise KitSourceError(detail or f"git clone failed for {url}")


def open_kit(source):
    """Return a Checkout for a local kit, git URL, or archive. Caller must close() it."""
    if not source:
        return Checkout(KIT, KIT, None, None)
    if os.path.isdir(source):
        root = find_kit_root(os.path.abspath(source))
        return Checkout(root, root, None, None)
    if os.path.isfile(source):
        if not is_archive_name(source):
            raise KitSourceError(f"{source} is not a kit directory, git URL, or archive")
        tmp = tempfile.TemporaryDirectory()
        try:
            root = extract_archive(source, os.path.join(tmp.name, "extract"))
        except Exception:
            tmp.cleanup()
            raise
        record = os.path.abspath(source)
        return Checkout(root, record, record, tmp.cleanup)
    if not is_url(source):
        raise KitSourceError(f"kit source not found: {source}")

    tmp = tempfile.TemporaryDirectory()
    try:
        if is_archive_name(source):
            filename = os.path.basename(source.split("?", 1)[0]) or "kit.tar.gz"
            archive = os.path.join(tmp.name, filename)
            _download(source, archive)
            root = extract_archive(archive, os.path.join(tmp.name, "extract"))
        else:
            dest = os.path.join(tmp.name, "kit")
            try:
                _clone(source, dest)
                root = find_kit_root(dest)
            except KitSourceError as clone_error:
                root = None
                last = clone_error
                for archive_url in github_archive_urls(source):
                    try:
                        archive = os.path.join(tmp.name, "fallback.tar.gz")
                        _download(archive_url, archive)
                        root = extract_archive(archive, os.path.join(tmp.name, "extract"))
                        break
                    except KitSourceError as err:
                        last = err
                if root is None:
                    raise KitSourceError(
                        f"could not clone {source} ({clone_error}); archive fallback failed: {last}"
                    ) from last
    except Exception:
        tmp.cleanup()
        raise
    return Checkout(root, source, source, tmp.cleanup)


def copy_tree(src, dst, force, report):
    if not os.path.isdir(src):
        return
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


def render_agents(checkout, project, resolved):
    with open(os.path.join(checkout.root, "templates", "AGENTS.md.template")) as fh:
        content = fh.read()
    commands = resolved["commands"]
    if checkout.kit_source:
        source_line = (
            f"- Kit source: `{checkout.kit_source}` "
            "(git URL or archive; the daily workflow checks it out to `.agent-kit-src`)\n"
        )
    else:
        source_line = ""
    replacements = {
        "{{project}}": project,
        "{{stack}}": resolved["stack"] or "unset",
        "{{layout}}": resolved["layout"],
        "{{cmd_install}}": stacklib.display_command(resolved["install"]),
        "{{cmd_test}}": stacklib.display_command(commands["test"]),
        "{{cmd_e2e}}": stacklib.display_command(commands["e2e"]),
        "{{cmd_lint}}": stacklib.display_command(commands["lint"]),
        "{{cmd_format}}": stacklib.display_command(commands["format"]),
        "{{cmd_typecheck}}": stacklib.display_command(commands["typecheck"]),
        "{{cmd_build}}": stacklib.display_command(commands["build"]),
        "{{cmd_migrate}}": stacklib.display_command(commands["migrate"]),
        "{{testing_notes}}": resolved["testing_notes"],
        "{{kit}}": checkout.kit_path,
        "{{kit_source_line}}": source_line,
        "{{kit_scripts}}": checkout.scripts_root,
        "{{base_branch}}": resolved["base_branch"],
    }
    for key, value in replacements.items():
        content = content.replace(key, value)
    return content


def _config_payload(existing, checkout, resolved, force):
    data = {
        "kit_path": checkout.kit_path,
    }
    if checkout.kit_source:
        data["kit_source"] = checkout.kit_source
    elif not force and existing.get("kit_source"):
        data["kit_source"] = existing["kit_source"]
    data["base_branch"] = resolved["base_branch"]
    data["stack"] = resolved["stack"]
    data["package_manager"] = resolved["package_manager"]
    data["commands"] = resolved["commands"]
    data["git_author"] = existing.get("git_author") or {
        "name": git_author.PLACEHOLDER_NAME,
        "email": git_author.PLACEHOLDER_EMAIL,
        "co_authored_by": False,
    }
    for key, value in existing.items():
        if key not in data:
            data[key] = value
    return data


def install(target, project=None, force=False, with_workflows=False, stack=None,
            base_branch=None, package_manager=None, commands=None, kit_source=None):
    checkout = open_kit(kit_source)
    try:
        return _install(
            target, checkout, project=project, force=force, with_workflows=with_workflows,
            stack=stack, base_branch=base_branch, package_manager=package_manager, commands=commands,
            explicit_source=kit_source is not None,
        )
    finally:
        checkout.close()


def _install(target, checkout, project, force, with_workflows, stack, base_branch,
             package_manager, commands, explicit_source):
    report = []
    project = project or os.path.basename(os.path.abspath(target))
    cursor = os.path.join(target, ".cursor")
    copy_tree(os.path.join(checkout.root, "agents"), os.path.join(cursor, "agents"), force, report)
    copy_tree(os.path.join(checkout.root, "skills"), os.path.join(cursor, "skills"), force, report)
    copy_tree(os.path.join(checkout.root, "rules"), os.path.join(cursor, "rules"), force, report)

    resolved = stacklib.resolve(
        target, stack=stack, package_manager=package_manager, base_branch=base_branch,
        commands=commands, use_file=True,
    )

    agents_md = os.path.join(target, "AGENTS.md")
    if os.path.exists(agents_md) and not force:
        report.append(("skipped", agents_md))
    else:
        with open(agents_md, "w") as fh:
            fh.write(render_agents(checkout, project, resolved))
        report.append(("wrote", agents_md))

    config_path = os.path.join(target, "agent-kit.json")
    explicit = any(value is not None for value in (stack, base_branch, package_manager, commands)) or explicit_source
    if os.path.exists(config_path) and not force and not explicit:
        report.append(("skipped", config_path))
    else:
        existing = stacklib.read_config(target)
        payload = _config_payload(existing, checkout, resolved, force)
        with open(config_path, "w") as fh:
            json.dump(payload, fh, indent=2)
            fh.write("\n")
        report.append(("wrote", config_path))

    gitignore = os.path.join(target, ".gitignore")
    if os.path.exists(gitignore):
        with open(gitignore) as fh:
            existing_ignore = fh.read()
    else:
        existing_ignore = ""
    if ".agent-kit/" not in existing_ignore.splitlines():
        with open(gitignore, "a") as fh:
            fh.write(("\n" if existing_ignore and not existing_ignore.endswith("\n") else "") + ".agent-kit/\n*-worktrees/\n")
        report.append(("wrote", gitignore))

    if with_workflows:
        copy_tree(
            os.path.join(checkout.root, "templates", "workflows"),
            os.path.join(target, ".github", "workflows"),
            force, report,
        )

    plans = os.path.join(target, "docs", "plans")
    os.makedirs(plans, exist_ok=True)
    keep = os.path.join(plans, ".gitkeep")
    if not os.path.exists(keep):
        open(keep, "w").close()
        report.append(("wrote", keep))
    return report


def _commands_from_args(args):
    mapping = {
        "test": args.cmd_test,
        "e2e": args.cmd_e2e,
        "lint": args.cmd_lint,
        "format": args.cmd_format,
        "typecheck": args.cmd_typecheck,
        "build": args.cmd_build,
        "migrate": args.cmd_migrate,
    }
    commands = {key: value for key, value in mapping.items() if value is not None}
    return commands or None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("target")
    ap.add_argument("--project")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--with-workflows", action="store_true")
    ap.add_argument("--stack", choices=list(stacklib.STACKS))
    ap.add_argument("--base-branch", help="override the detected base branch (for example develop)")
    ap.add_argument("--package-manager", choices=["npm", "yarn", "pnpm"])
    ap.add_argument("--kit-source", help="local kit directory, git URL, or .tar.gz/.tgz/.zip archive")
    ap.add_argument("--test", dest="cmd_test")
    ap.add_argument("--e2e", dest="cmd_e2e")
    ap.add_argument("--lint", dest="cmd_lint")
    ap.add_argument("--format", dest="cmd_format")
    ap.add_argument("--typecheck", dest="cmd_typecheck")
    ap.add_argument("--build", dest="cmd_build")
    ap.add_argument("--migrate", dest="cmd_migrate")
    args = ap.parse_args(argv)
    if not os.path.isdir(args.target):
        print(f"error: {args.target} is not a directory", file=sys.stderr)
        return 1
    try:
        report = install(
            args.target, args.project, args.force, args.with_workflows,
            stack=args.stack, base_branch=args.base_branch, package_manager=args.package_manager,
            commands=_commands_from_args(args), kit_source=args.kit_source,
        )
    except (KitSourceError, stacklib.StackError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    for status, path in report:
        print(f"{status:8} {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
