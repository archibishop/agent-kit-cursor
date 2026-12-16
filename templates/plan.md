---
issue: 42
task: 42-2
project: example-app
branch: agent/42-2-tax-rounding
architect: none          # none | required | done
risk: low                # low | high
max_lines: 300
---

## Goal
One or two sentences describing the behaviour that changes.

## Acceptance Criteria
- [ ] Tax rounds half-down to 2 decimal places → test_calculate_tax_rounds_half_down
- [ ] Each criterion names the test that proves it

## Non-goals
- Do not change rounding outside calculate_tax

## Files to change
- src/billing.py — calculate_tax
- tests/test_billing.py — add cases

## Files you may read (not change)
- src/models/invoice.py

## Context (from context store or explorer)
- src/billing.py — "Invoice creation and tax calculation"
  def calculate_tax(amount: Decimal, region: str) -> Decimal

## Lessons for these paths
- Billing tests need the stripe_mock fixture

## Constraints
- Do not change the public signature of calculate_tax
- No new dependencies

## Test command
pytest tests/test_billing.py -q

The line above is an example for a pytest project. Use the project's command from agent-kit.json.
Python/Django: `pytest` or `python manage.py test` (pytest or Django TestCase, `tests/test_*.py`).
Node: `npm test` (Jest, `*.test.ts` or `*.spec.ts`).
NestJS: `npm test` for `*.spec.ts`, and `npm run test:e2e` for `test/*.e2e-spec.ts` (Jest and Supertest).

## Manual test
1. Call the endpoint with amount 100.005
2. Expect tax 18.00 (not 18.01)
