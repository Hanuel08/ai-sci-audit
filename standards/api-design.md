# API Design

## Resources
- Nouns, not verbs. POST /orders not POST /createOrder.
- Plural for collections, singular for single resources.
- Use HTTP semantics correctly: GET safe, PUT idempotent, POST creates, PATCH partial update, DELETE removes.

## Status codes
- 2xx success, 3xx redirect, 4xx client error, 5xx server error.
- 400 malformed, 401 unauthenticated, 403 unauthorized, 404 not found, 409 conflict, 422 semantically invalid, 429 rate limited.

## Payloads
- JSON by default. Consistent envelope (either always wrap or never - pick one).
- Errors include a stable code, a human message, and optionally details.
- Pagination is explicit (cursor preferred for stability; offset only when justified).

## Versioning
- Version in the URL (/v1/) or in a media type - but commit to one.
- Adding optional fields is non-breaking; removing or changing semantics is breaking.
- Deprecations get a migration window and public notice.

