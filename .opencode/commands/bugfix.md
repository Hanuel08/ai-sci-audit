---
description: Investigate a defect, identify its root cause, implement a focused fix, and verify it.
agent: orchestrator
---
# /bugfix

Investigate and fix the reported defect:

$ARGUMENTS

## Workflow
1. Reproduce the issue or document why it cannot be reproduced.
2. Delegate root-cause investigation to `debugging`; require evidence, not guesses.
3. Confirm the cause and affected execution paths before proposing a change.
4. Delegate the minimal fix to `engineering`. Use a relevant specialized agent only when the domain requires it.
5. Delegate a regression test to `testing`; prefer a test that demonstrates the failure before the fix.
6. Request an independent review from `code-review`.
7. Run the relevant checks and report exact commands and outcomes.

Do not bundle unrelated refactoring. Do not claim verification that was not performed. Never perform destructive operations or production changes without explicit approval.

## Output
Reproduction, root cause and evidence, implementation summary, regression test, review findings, verification, and remaining risks.
