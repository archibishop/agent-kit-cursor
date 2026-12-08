---
name: create-pr
description: Create a pull request for the current changes. Include the manual test plan.
---

1. Check status and diff.
2. Ensure changes are committed under the commit-as-user rule (author and committer from `git_author`, never Cursor Agent or cursoragent@cursor.com).
3. Before pushing, check `git log -1 --format='%an <%ae> / %cn <%ce>'`. If the author or committer is wrong, fix it with `git commit --amend --reset-author --no-edit` before pushing. Never force-push a branch other people already use without the user's say-so.
4. Push the branch.
5. Create PR with clear title and description that includes: what changed, why, how to test, and the full manual test plan. Start from templates/pr-body.md. Add a Cursor `Co-authored-by` trailer only when `git_author.co_authored_by` is true.
6. Return the PR URL.
