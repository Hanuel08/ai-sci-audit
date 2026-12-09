# Error Handling

## Principles
- Every failure has a category: user error, environment error, programmer error, external failure.
- Handle at the layer that can do something about it. Do not catch what you cannot handle.
- Never swallow errors silently. Log at the boundary where context is richest.

## User-facing
- Users see actionable messages, not stack traces.
- Forms identify which field failed and why.
- Unexpected errors get a generic message plus a correlation id for support.

## Developer-facing
- Stack traces, request ids, and relevant state go to logs, not responses.
- Log once per failure, at the boundary, with enough context to reproduce.
- Do not log secrets, tokens, passwords, or sensitive payloads.

## Retries
- Retry only idempotent operations.
- Use exponential backoff with jitter and a bounded ceiling.
- Surface persistent failures; do not retry forever.

