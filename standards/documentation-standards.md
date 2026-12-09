# Documentation Standards

## README
Every repo has a README with:
- What the project is, in one paragraph.
- How to install, run, and test.
- Configuration (env vars, names only - never values).
- Where to go for deeper docs.

## API documentation
- Document request, response, status codes, errors, auth, and rate limits.
- Show a working example for each endpoint.
- Document deprecations and migrations.

## ADRs (Architecture Decision Records)
Write an ADR when:
- You choose between two non-trivial alternatives.
- The decision is hard to reverse.
- Future maintainers would otherwise wonder "why".

## Inline docs
- Only for non-obvious code. Skip for getters, trivial functions, and anything already clear.
- Update inline docs when the code changes. Stale docs are worse than none.

