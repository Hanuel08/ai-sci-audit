# Logging and Observability

## Logs
- Structured (JSON) in production. Text is fine locally.
- Levels: debug for local, info for state changes, warn for recoverable oddities, error for failures needing attention.
- Include a correlation id across services.
- Never log secrets, tokens, passwords, full PII, or request bodies of sensitive endpoints.

## Metrics
- Measure what users experience: latency (p50/p95/p99), error rate, throughput.
- Business metrics where relevant (signups, orders, conversions), not only technical ones.

## Traces
- Instrument service-to-service calls, database queries, and external API calls.
- One trace per user-visible operation.

## Alerts
- Alert on symptoms (error rate, latency) before causes (CPU, memory).
- Every alert has a runbook and an owner. No alert should page someone without an action to take.

