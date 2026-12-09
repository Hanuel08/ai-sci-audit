# Coding Standards

## General
- Optimize for readability first. Clever code is a liability unless justified.
- Names describe intent, not implementation (isReady, not flag2).
- Functions do one thing. If the docstring needs "and", split it.
- Prefer explicit over implicit. Avoid magic values; name constants.
- No dead code. Delete it; version control remembers.

## Errors
- Never swallow errors silently.
- Error messages describe the user-facing failure; logs contain diagnostic detail.
- Do not expose stack traces, internal paths, or SQL to end users.

## Dependencies
- Justify every new dependency in the PR description.
- Pin versions where the ecosystem supports it.
- Prefer the standard library when it is adequate.

## Comments
- Explain why, not what. The code already says what.
- Delete comments that restate the code.
- Update comments when you change the code; a stale comment is worse than none.

