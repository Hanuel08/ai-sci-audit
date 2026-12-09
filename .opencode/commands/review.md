---
description: Independently review the current changes for defects and regressions.
agent: code-review
---
# /review

Review the current diff or the following scope:

$ARGUMENTS

## Review checklist
- Correctness and acceptance-criteria coverage.
- Edge cases, failure paths, state and concurrency behavior.
- Test quality and missing regression coverage.
- Security, privacy, authorization, and secret handling.
- Performance and resource usage.
- Maintainability and consistency with repository standards.
- API, data, and backward compatibility.

Report actionable findings only. Include severity, file and line, concrete scenario, impact, and a recommended fix. Do not edit files.

## Output
Findings ordered by severity, positive observations where useful, and a verdict: approve, approve with notes, or request changes.
