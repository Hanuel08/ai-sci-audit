---
description: Plan, implement, test, and review a new feature.
agent: orchestrator
---
# /feature

Deliver the requested feature:

$ARGUMENTS

## Workflow
1. **Clarify:** establish the goal, constraints, and observable acceptance criteria. Ask only essential questions.
2. **Plan:** delegate to `planning`. Do not begin implementation until scope and material trade-offs are clear.
3. **Research:** use `research` when external APIs, version-specific behavior, dependencies, or unfamiliar technologies need verification.
4. **Design:** consult `architecture` when the change affects system boundaries, data models, or public contracts.
5. **Implement:** delegate focused work to `engineering`. Add a specialized agent only when its domain expertise materially helps. Specialized agent IDs use the `specialized/<category>/<agent>` path form.
6. **Test:** delegate test design and execution to `testing`.
7. **Review:** request an independent review from `code-review`; request `specialized/quality/accessibility` or other relevant specialists when applicable.
8. **Verify:** inspect the diff and report the exact checks executed, results, and unverified areas.

Respect repository instructions and standards. Keep changes scoped. Do not deploy, migrate production data, or perform destructive operations without explicit approval.

## Output
Goal, plan, decisions, files changed, tests and checks, review findings, risks, and follow-ups.
