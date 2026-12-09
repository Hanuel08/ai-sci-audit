---
description: Create or update accurate project documentation.
agent: documentation
---
# /docs

Create or update documentation for:

$ARGUMENTS

## Scope
- README and setup instructions when installation, usage, or public behavior changes.
- API documentation for contracts, authentication, validation, and errors.
- Architecture Decision Records for significant technical decisions.
- Inline documentation only for non-obvious behavior or constraints.

## Workflow
1. Inspect existing documentation and the implementation it describes.
2. Identify the intended audience and the source of truth.
3. Update only the relevant documents, preserving project conventions.
4. Verify commands, paths, examples, and links against the repository.
5. Identify stale documentation that remains outside the requested scope.

Do not document behavior that is not supported by the code or verified sources.

## Output
Files changed, intended audience, facts verified, and known documentation gaps.
