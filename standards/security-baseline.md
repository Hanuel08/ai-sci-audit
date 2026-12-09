# Security Baseline

## Always
- Validate input at trust boundaries. Never trust client-side validation.
- Enforce authorization on the server for every protected operation.
- Use parameterized queries. Never concatenate SQL.
- Secrets come from the environment or a secret manager. Never commit them, never log them, never echo them in errors.
- Hash passwords with a modern algorithm (argon2, bcrypt, scrypt). Never with MD5/SHA alone.

## Dependencies
- Review new packages: origin, maintainer history, license, known CVEs.
- Keep dependency versions patched; enable automated alerts.

## Data
- Minimize collection. If you do not need it, do not store it.
- Encrypt sensitive data in transit (TLS) and at rest where the platform allows.
- Define retention. Delete what the product no longer needs.

## AI features
- Treat model output as untrusted.
- Do not let prompts be the only authorization boundary.
- Isolate tool use; require human confirmation for high-impact actions.

