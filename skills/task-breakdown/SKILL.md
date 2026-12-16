---
name: task-breakdown
description: Break a feature, ticket, or goal into atomic tasks with acceptance criteria, progress analysis, and learning needs. Use when planning work.
---

1. Clarify the goal.
2. Summarize current state.
3. Break remaining work into small independent tasks.
4. For each task include acceptance criteria, size, dependencies, unit test expectations, and manual test expectations. Name the test files for the stack in `agent-kit.json`: pytest or Django TestCase (`tests/test_*.py`) for Python/Django, Jest (`*.spec.ts` / `*.test.ts`) for Node, and Jest plus Supertest (`*.spec.ts`, `test/*.e2e-spec.ts`) for NestJS.
5. Flag learning needs.
6. Recommend implementation order.
