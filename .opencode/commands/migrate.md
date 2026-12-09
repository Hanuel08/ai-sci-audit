---
description: Plan and carry out a migration with explicit safety and rollback controls.
agent: orchestrator
---
# /migrate

Assess and, if approved, perform this migration:

$ARGUMENTS

## Workflow
1. Classify the migration: schema, data, dependency, runtime, or infrastructure.
2. Delegate planning to `planning`; consult `architecture` and the exact specialist IDs that match the migration: `specialized/web-development/database`, `specialized/infrastructure/database-admin`, `specialized/infrastructure/cloud`, or `specialized/infrastructure/linux`.
3. Identify compatibility requirements, data-loss risks, downtime, and affected consumers.
4. Define a rollback or forward-recovery procedure and explain its limitations.
5. Prepare a dry run using a safe local or staging environment.
6. Present the plan, risks, backup status, and exact production impact for approval.
7. Do not execute production or destructive steps until the user explicitly approves them.
8. Verify post-migration integrity and application health.

## Output
Migration classification, ordered plan, backup and rollback strategy, dry-run evidence, approval status, verification, and unresolved risks.
