"""GitHub access through the `gh` CLI. The runner is injectable for tests."""
import json
import subprocess


class ForgeError(RuntimeError):
    pass


def gh_runner(args, input=None, cwd=None):
    result = subprocess.run(
        ["gh", *args], input=input, cwd=cwd, capture_output=True, text=True
    )
    if result.returncode != 0:
        raise ForgeError(f"gh {' '.join(args[:3])} failed: {result.stderr.strip()}")
    return result.stdout


class GitHub:
    def __init__(self, runner=gh_runner, cwd=None):
        self.runner = runner
        self.cwd = cwd

    def _json(self, args):
        out = self.runner(args, cwd=self.cwd)
        return json.loads(out) if out.strip() else []

    def list_issues(self, label, exclude_label=None, state="open", search=None, limit=100):
        args = ["issue", "list", "--label", label, "--state", state, "--limit", str(limit),
                "--json", "number,title,body,url,labels,createdAt"]
        if search:
            args += ["--search", search]
        issues = self._json(args)
        if exclude_label:
            issues = [i for i in issues if exclude_label not in {l["name"] for l in i.get("labels", [])}]
        return issues

    def set_labels(self, issue, add=(), remove=()):
        args = ["issue", "edit", str(issue)]
        for label in add:
            args += ["--add-label", label]
        for label in remove:
            args += ["--remove-label", label]
        if len(args) > 3:
            self.runner(args, cwd=self.cwd)

    def create_pr(self, branch, base, title, body):
        out = self.runner(
            ["pr", "create", "--head", branch, "--base", base, "--title", title, "--body-file", "-"],
            input=body, cwd=self.cwd,
        )
        lines = [l for l in out.strip().splitlines() if l.strip()]
        return lines[-1] if lines else ""

    def merged_prs(self, since_date):
        return self._json([
            "pr", "list", "--state", "merged", "--search", f"merged:>={since_date}", "--limit", "200",
            "--json", "number,title,body,url,createdAt,mergedAt,headRefName,additions,deletions",
        ])

    def bug_issues(self, label, since_date):
        return self._json([
            "issue", "list", "--label", label, "--state", "all", "--search", f"created:>={since_date}",
            "--limit", "200", "--json", "number,title,body,url,createdAt",
        ])
