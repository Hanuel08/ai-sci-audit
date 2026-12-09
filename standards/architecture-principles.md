# Architecture Principles

## Boundaries
- Separate domain logic from transport (HTTP, CLI, queue).
- Depend on interfaces at boundaries, not on concrete providers.
- Keep platform/framework code at the edges; testable logic stays in the core.

## Data
- One source of truth per fact.
- Prefer making invalid states unrepresentable (types, schemas, constraints).
- Migrations are additive by default; destructive changes require explicit approval and a recovery plan.

## Failure
- Make failure modes explicit: timeouts, retries (only idempotent), fallbacks, circuit breakers.
- Do not swallow errors. Propagate or handle deliberately.
- Degrade gracefully; never fail silently.

## Complexity
- Add a layer only when it earns its place. YAGNI is a default, not a rule.
- Prefer boring technology. Novelty has a maintenance cost paid by future maintainers.
- If you cannot explain the architecture in a paragraph, it is too complicated.

