---
description: Refactor a code area while preserving externally observable behavior.
agent: orchestrator
---
# /refactor

Refactor the following area:

$ARGUMENTS

## Rules
1. Confirm the intended scope and existing behavior.
2. Establish a test baseline before changing code; report pre-existing failures.
3. Delegate the plan to `planning` when scope is non-trivial.
4. Delegate implementation to `engineering` in small, reviewable steps.
5. If behavior is untested, ask `testing` to add characterization tests first.
6. Do not bundle unrelated bug fixes or feature changes. If a defect is discovered, report it separately.
7. Request an independent review from `code-review`.
8. Run relevant checks and inspect the final diff.

Do not claim behavior was preserved without relevant evidence.

## Output
Scope, design rationale, files changed, baseline and final test results, review findings, and deferred issues.
