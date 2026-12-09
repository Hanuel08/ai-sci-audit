# Testing Strategy

## Levels
- Unit - pure logic, fast, no I/O. The bulk of tests.
- Integration - boundaries: database, HTTP, external services via test doubles.
- End-to-end - critical user journeys only; expensive, keep small.

## What to test
- Happy path, boundaries, invalid input, error paths.
- Regression tests for every fixed bug (fails before, passes after).
- Behavior, not implementation. If a refactor breaks tests without changing behavior, the test was wrong.

## What not to test
- Framework internals, language features, trivial getters.
- Third-party libraries (test your integration with them, not them).

## Conventions
- Tests are deterministic; no sleep, no real external calls.
- One behavior per test; the name states the behavior.
- Use fixtures and factories; avoid shared mutable state.
- Coverage is a diagnostic, not a goal.

