---
description: Design, add, and run tests for the requested behavior.
agent: testing
---
# /test

Test the following behavior or area:

$ARGUMENTS

## Approach
1. Identify the public behavior and relevant acceptance criteria.
2. Inspect existing test frameworks, fixtures, and conventions.
3. Cover happy paths, boundaries, invalid input, error paths, and regressions.
4. Prefer deterministic tests that do not depend on real external services.
5. Add or update tests without weakening existing assertions.
6. Run focused tests first, then broader checks when practical.
7. Report failures, skipped tests, and environment limitations honestly.

## Output
Test scenarios, files changed, exact commands and results, uncovered behavior, and recommended follow-up tests.
