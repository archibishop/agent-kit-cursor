# ADR 0004: Local SQLite context store with path-scoped lessons

## Context

The planner should look files up instead of reading the tree. The index has to
be cheap to rebuild on a laptop and in CI. Lessons have to be reviewed and
have to survive a clean checkout. [`context/README.md`](../../context/README.md)
records that a server database was considered and rejected for this kit.

## Decision

[`scripts/ctx.py`](../../scripts/ctx.py) keeps a SQLite file at
`.agent-kit/ctx.db`, git-ignored. `index` walks `git ls-files`, skips lockfiles
and files over 200,000 bytes, and updates a row when size or mtime changes.
Python is summarized with `ast`. Other indexed languages use a light signature
regex. Numbered files in [`context/migrations/`](../../context/migrations) are
applied in order and recorded in `schema_migrations`.

Lessons live in the committed file `docs/lessons.jsonl`. Each line has a
timestamp, path globs, text, and a source. `lessons for` returns the texts
whose globs match the paths the caller names. The verifier appends a lesson
for each `LESSON:` line, scoped to the task's files. The planner prompt
includes lookup hits and those lessons. The daily workflow opens a PR when the
JSONL file changes.

## Consequences

Lookup needs no service and no extra package. Deleting `.agent-kit/` only
drops the index; the next `index` rebuilds it. Lessons go through review
because they are commits. Matching is glob-based, so a lesson on `src/*.py`
follows that pattern and nothing smarter. There is no symbol graph and no
framework-specific index.

## Status

Accepted
