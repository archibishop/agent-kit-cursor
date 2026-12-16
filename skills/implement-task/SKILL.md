---
name: implement-task
description: Implement exactly one plan file in the current worktree. Use when given a plan path.
---

1. Read the plan file completely.
2. Read only the listed files.
3. Write unit tests first for new behaviour.
4. Implement the change.
5. Run the plan's test command.
6. Commit under the commit-as-user rule. Set `git config user.name` and `git config user.email` from `git_author` before the first commit (`scripts/git_author.py apply` in the kit). Author and committer are that identity. Never commit as Cursor Agent or cursoragent@cursor.com. Add a Cursor `Co-authored-by` trailer only when `git_author.co_authored_by` is true.
7. Produce a 3-line summary.
8. Do not explore outside the plan.
