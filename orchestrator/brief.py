#!/usr/bin/env python3
"""Daily brief: what shipped, quality next to volume, cost, and what to learn.

Deterministic: gathers merged PRs, state, events, and lessons, then renders
Markdown. Writes <project>/docs/briefs/<date>.md unless --stdout is given.
In local mode the brief is written under $AGENT_KIT_HOME/<repo-slug>/briefs/.

Usage: brief.py [--project DIR] [--date YYYY-MM-DD] [--hours 24] [--stdout]
"""
import argparse
import datetime
import os
import re
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import config as config_mod  # noqa: E402
import ctx  # noqa: E402
import localmode  # noqa: E402
from forge import GitHub  # noqa: E402
from state import Events, State  # noqa: E402


def parse_ts(value):
    return datetime.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)


def refs(text):
    return {int(n) for n in re.findall(r"#(\d+)", text or "")}


def median(values):
    return round(statistics.median(values), 1) if values else None


def collect(cfg, state, events, merged_prs, bug_issues, lessons, since, until):
    """Pure function over already-fetched data so it is easy to test."""
    prefixes = tuple(cfg["branch_prefixes"])
    state_urls = {t.get("pr_url") for t in state.tasks.values() if t.get("pr_url")}
    agent_prs = [p for p in merged_prs
                 if p["headRefName"].startswith(prefixes) or p["url"] in state_urls]
    agent_pr_numbers = {p["number"] for p in agent_prs}

    reverted = set()
    for pr in merged_prs:
        if pr["title"].lower().startswith("revert"):
            reverted |= (refs(pr["title"]) | refs(pr["body"])) & agent_pr_numbers

    post_merge_bugs = [b for b in bug_issues if refs(b["title"] + " " + b.get("body", "")) & agent_pr_numbers]

    review_hours = [
        (parse_ts(p["mergedAt"]) - parse_ts(p["createdAt"])).total_seconds() / 3600 for p in agent_prs
    ]
    diff_sizes = [p.get("additions", 0) + p.get("deletions", 0) for p in agent_prs]

    window = [e for e in events if since <= parse_ts(e["ts"]) < until]
    tokens_by_step = {}
    for e in window:
        tokens_by_step[e["step"]] = tokens_by_step.get(e["step"], 0) + e["tokens"]
    total_tokens = sum(tokens_by_step.values())
    estimated = any(e["tokens_estimated"] for e in window if e["tokens"])

    tasks = list(state.tasks.values())
    opened = [t for t in tasks if t.get("pr_opened_at") and since <= parse_ts(t["pr_opened_at"]) < until]
    first_pass = [t for t in opened if t["attempts"] == 1]
    failures = {}
    for e in window:
        if not e["ok"] and e["step"] in ("precheck", "qa", "code", "plan"):
            key = f"{e['step']}: {e['detail'].splitlines()[0][:100] if e['detail'] else 'failed'}"
            failures[key] = failures.get(key, 0) + 1

    return {
        "merged": agent_prs,
        "opened": opened,
        "first_pass_rate": round(100 * len(first_pass) / len(opened)) if opened else None,
        "reverted": sorted(reverted),
        "revert_rate": round(100 * len(reverted) / len(agent_prs)) if agent_prs else None,
        "post_merge_bugs": post_merge_bugs,
        "review_hours_median": median(review_hours),
        "diff_lines_median": median(diff_sizes),
        "tokens_by_step": tokens_by_step,
        "total_tokens": total_tokens,
        "tokens_estimated": estimated,
        "tokens_per_pr": round(total_tokens / len(opened)) if opened and total_tokens else None,
        "failures": sorted(failures.items(), key=lambda kv: -kv[1]),
        "open_tasks": [t for t in tasks if t["status"] in ("planned", "rework", "coded", "checked", "verified")],
        "failed_tasks": [t for t in tasks if t["status"] == "failed"],
        "lessons": [l for l in lessons if since <= parse_ts(l["ts"]) < until],
    }


def fmt(value, suffix=""):
    return "n/a" if value is None else f"{value}{suffix}"


def render(data, date, queue_size=None):
    out = [f"# Daily brief {date}", ""]
    out += ["## Shipped", ""]
    if data["merged"]:
        out += [f"- #{p['number']} {p['title']} ({p['url']})" for p in data["merged"]]
    else:
        out.append("- No agent PRs merged in this window.")
    out += ["", f"Opened in this window: {len(data['opened'])}", ""]

    out += ["## Quality next to volume", "",
            f"- Merged agent PRs: {len(data['merged'])}",
            f"- First-pass rate (opened without rework): {fmt(data['first_pass_rate'], '%')}",
            f"- Reverted: {len(data['reverted'])} ({fmt(data['revert_rate'], '%')} of merged)",
            f"- Post-merge bugs referencing agent PRs: {len(data['post_merge_bugs'])}",
            f"- Median PR open-to-merge time (human review proxy): {fmt(data['review_hours_median'], ' h')}",
            f"- Median diff size: {fmt(data['diff_lines_median'], ' lines')}", ""]
    for bug in data["post_merge_bugs"]:
        out.append(f"  - bug #{bug['number']}: {bug['title']}")

    marker = " (estimated)" if data["tokens_estimated"] else ""
    out += ["", "## Cost", "",
            f"- Total tokens{marker}: {data['total_tokens']}",
            f"- Tokens per opened PR: {fmt(data['tokens_per_pr'])}"]
    for step, tokens in sorted(data["tokens_by_step"].items()):
        if tokens:
            out.append(f"  - {step}: {tokens}")

    out += ["", "## What is next", ""]
    if queue_size is not None:
        out.append(f"- Issues labelled agent-ready waiting: {queue_size}")
    for t in data["open_tasks"]:
        out.append(f"- {t['id']} ({t['status']}, attempts {t['attempts']}) on {t['branch']}")
    for t in data["failed_tasks"]:
        out.append(f"- FAILED {t['id']}: {t.get('fail_reason', 'unknown')}")
    if not (data["open_tasks"] or data["failed_tasks"] or queue_size):
        out.append("- Nothing in flight.")

    out += ["", "## What to learn", ""]
    if data["lessons"]:
        out += [f"- {l['text']} ({', '.join(l['paths'])})" for l in data["lessons"]]
    if data["failures"]:
        out.append("")
        out.append("Recurring failure reasons (improve the planner or skills if these repeat):")
        out += [f"- {n}x {reason}" for reason, n in data["failures"][:5]]
    if not (data["lessons"] or data["failures"]):
        out.append("- No new lessons.")
    return "\n".join(out) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--project", default=".")
    ap.add_argument("--config", help="config file applied after <project>/agent-kit.json")
    ap.add_argument("--base-branch", help="override base_branch from config")
    ap.add_argument("--local", action="store_true",
                    help="read state and write the brief under AGENT_KIT_HOME")
    ap.add_argument("--date", help="end of the window, default today (UTC)")
    ap.add_argument("--hours", type=int, default=24)
    ap.add_argument("--stdout", action="store_true")
    args = ap.parse_args(argv)

    project = os.path.abspath(args.project)
    overrides = {}
    if args.base_branch:
        overrides["base_branch"] = args.base_branch
    if args.local:
        overrides["local_mode"] = True
    cfg = config_mod.load(project, args.config, overrides or None)
    if args.date:
        until = datetime.datetime.strptime(args.date, "%Y-%m-%d").replace(tzinfo=datetime.timezone.utc) \
            + datetime.timedelta(days=1)
    else:
        until = datetime.datetime.now(datetime.timezone.utc)
    since = until - datetime.timedelta(hours=args.hours)
    date = (until - datetime.timedelta(seconds=1)).strftime("%Y-%m-%d")
    since_date = since.strftime("%Y-%m-%d")

    paths = localmode.layout(project, cfg)
    state_dir = paths["state"]
    state = State(os.path.join(state_dir, "state.json"))
    events = Events(os.path.join(state_dir, "events.jsonl")).read()
    forge = GitHub(cwd=project)
    try:
        merged = [p for p in forge.merged_prs(since_date) if since <= parse_ts(p["mergedAt"]) < until]
        bugs = forge.bug_issues(cfg["bug_label"], since_date)
        queue = len(forge.list_issues(cfg["label"], exclude_label=cfg["pr_label"]))
    except Exception as exc:
        print(f"warning: forge data unavailable ({exc}); brief covers local state only", file=sys.stderr)
        merged, bugs, queue = [], [], None

    data = collect(cfg, state, events, merged, bugs, ctx.read_lessons(project, state_dir=paths["ctx_state"]), since, until)
    text = render(data, date, queue)
    if args.stdout:
        print(text, end="")
    else:
        path = os.path.join(paths["briefs"], f"{date}.md")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(text)
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
