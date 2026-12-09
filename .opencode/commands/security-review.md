---
description: Perform a defensive security review of the requested code or changes.
agent: security
---
# /security-review

Review the security of:

$ARGUMENTS

## Scope
- Authentication and server-side authorization.
- Input validation at trust boundaries and safe output encoding.
- Secret storage, exposure, and logging.
- SQL, NoSQL, command, template, path, and deserialization injection.
- Dependency provenance, maintenance, and known vulnerabilities.
- Data minimization, retention, and transport/storage protection.
- File upload, session, and configuration handling.
- AI-specific prompt injection, tool authorization, and untrusted model output where relevant.

Do not run intrusive scans or modify files. Do not claim a system is secure based on a limited review.

## Output
Findings grouped by Critical, High, Medium, Low, and Informational, with evidence, impact, affected files, remediation, and review limitations.
