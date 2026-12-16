---
name: testing-standards
description: Ensure every piece of work includes unit tests and a manual test plan. Use when implementing features, fixing bugs, or before opening a PR.
---

# Testing Standards

Every change must include automated unit tests and a clear manual test plan.

## Rules
- New behavior requires unit tests.
- Bug fixes require a regression test.
- Prefer testing public interfaces.
- Tests must be deterministic and fast.
- Always provide a short manual verification checklist.
- Read `stack` and `commands` in `agent-kit.json` (and the Commands section of AGENTS.md) before choosing a runner or a file name.

## Stack
- Python/Django (`stack` is `django` or `python`): pytest, or Django TestCase when the repo uses `python manage.py test`. Name files `tests/test_*.py` or `test_*.py`.
- Node (`stack` is `node`): Jest. Name files `*.test.ts`, `*.test.js`, or `*.spec.ts`.
- NestJS (`stack` is `nestjs`): Jest unit tests colocated as `*.spec.ts`, and Supertest end-to-end tests in `test/*.e2e-spec.ts`. Run `commands.test` and `commands.e2e`.

## Steps
1. Identify the behavior being added or changed.
2. Write or update unit tests covering happy path, edge cases, and error cases.
3. Run the relevant tests and confirm they pass.
4. Produce a manual test plan.
5. If tests are missing or failing, address them before finishing.

## Manual Test Plan Format
```
### Manual Tests
- [ ] Step with expected result
- [ ] Edge case
- [ ] Error case
```

## Output Requirements
### Tests Added/Updated
- List of test files and coverage

### Manual Test Plan
- Checklist

### Test Results
- Command and summary
