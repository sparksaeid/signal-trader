# Contract - Tenancy and isolation

**Feature**: `001-platform-v1`

## Invariants

1. Every tenant table has `owner_id NOT NULL` with `ON DELETE CASCADE`.
2. Every tenant repository inherits `OwnerScopedRepository` and builds reads through
   `scoped()` / `scoped_on()`.
3. A request's owner comes only from a verified JWT claim. No body, query or path value
   selects a tenant.
4. A cached value (adapter, mark, hub history, entitlements) is keyed by owner id.
5. An admin may read across tenants only through an explicit admin repository method that
   is named `admin_*`, audited and tested. In v1 the admin UI lists aggregate metadata;
   it does not expose another tenant's trades or keys.

## Negative tests

- `GET /api/v1/trades/{id}` for another tenant returns 404.
- `PATCH /api/v1/accounts/{id}` for another tenant returns 404.
- A WebSocket token for A never receives an event whose payload was produced for B.
- A repository instance constructed for A cannot return B's row even when passed B's id.
- An unauthenticated request to any non-health route returns 401.
- A suspended user's token can read but not write a trade.

## Enforcement

- Metadata test over `Base.metadata`.
- AST test over `src/db/repositories/*.py`.
- API integration test with two seeded tenants.
- A CI check fails if a new model with `owner_id` is missing from the scoped list.

## Exceptions

`system_state`, `subscription_plan`, `owner`, `owner_defaults` (keyed by owner id) and
`idempotency` are intentionally not owner-scoped. Each exception is listed in
`tests/unit/test_owner_scoping.py` with a reason.
