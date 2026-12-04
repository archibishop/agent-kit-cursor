# Context store

`scripts/ctx.py` keeps a small, per-project map of the codebase so agents can
look files up instead of exploring. The map is a SQLite database at
`<project>/.agent-kit/ctx.db`, built from `git ls-files`, and is cheap to
rebuild: `ctx.py index` is incremental and the database is git-ignored.

- `migrations/*.sql` are applied in order by `ctx.py` and recorded in
  `schema_migrations`. Add new numbered files to evolve the schema.
- Lessons are *not* stored in the database. They live in the project's
  `docs/lessons.jsonl` so they are committed, reviewed, and survive CI runs.

The guide describes this store as optional, with a docker-compose database.
SQLite needs no service and no dependency, so the kit ships that. If you
outgrow it, keep the `ctx.py` CLI contract (`index`, `lookup`, `map`,
`lessons`) and swap the storage behind it.
