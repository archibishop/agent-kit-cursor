---
name: daily-brief
description: Produce a daily brief of what shipped, what is next, and what to learn.
---

1. Run `python3 <kit>/orchestrator/brief.py --project .` (see AGENTS.md for the kit path; the kit scripts stay Python on Django and Node repos). It gathers merged PRs,
   quality numbers (first-pass rate, reverts, post-merge bugs, review time), token cost, open work, and new lessons,
   and writes docs/briefs/<date>.md.
2. Read the file and add a short narrative at the top: what shipped, what is next, what to learn.
3. Do not recompute numbers by hand; the script is the source of truth.
