# Git Conventions

## Commit messages
Use Conventional Commits:

    <type>(<scope>): <subject>

    <body>

    <footer>

- Types: feat, fix, docs, style, refactor, test, chore, perf, ci, build.
- Subject in imperative mood, up to 72 characters, no trailing period.
- Body explains why, wrapped at 72 characters.

## Branches
- main is always deployable.
- Feature branches: feat/<short-description>.
- Fix branches: fix/<short-description>.
- Rebase before merge to keep history linear unless the team uses merge commits.

## Pull requests
- One logical change per PR. If the title needs "and", split it.
- Description explains the problem, the approach, and how it was verified.
- Link the issue. Mark as draft until ready for review.
- Do not merge with failing CI or unresolved blocking comments.

