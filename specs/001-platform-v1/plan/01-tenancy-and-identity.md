# Plan 01 - Tenancy and identity

**Feature**: `001-platform-v1`

## Model

`owner` remains the tenant table. The name is historical but the row is the user. Each
row gains:

- `role`: `USER` or `ADMIN`.
- `status`: `ACTIVE`, `SUSPENDED` or `DELETED`.
- `last_seen_at`, `photo_url` (optional display fields).
- `trial_started_at`, `trial_ends_at`.
- `telegram_session` relationship (one active session row).

A separate `telegram_session` table holds the encrypted session string, phone, status,
last error and timestamps. It is not a column on `owner` because login attempts,
revocations and error history are their own concern.

## Authentication

1. The Mini App sends `initData` to `POST /api/v1/auth/telegram`.
2. The server verifies the HMAC with the bot token. It does not require the id to match
   `OWNER_TELEGRAM_ID`.
3. The server upserts an `owner` row by `telegram_user_id`.
4. If the id is listed in `ADMIN_TELEGRAM_IDS` and the row is not admin, promote it and
   audit the change.
5. If the user has no subscription, create a trial subscription according to the current
   trial plan, or return `subscription_required`.
6. Mint a JWT with `sub=owner_id`, `tg=telegram_user_id`, `role`, `jti`, `exp`.
7. Every request re-reads the user row and rejects a suspended/deleted user.

`owner_telegram_id` is removed from required settings. It remains as an optional
"legacy owner" alias only for migration scripts; no runtime gate uses it.

## Request-scoped unit of work

`UnitOfWorkFactory` keeps its constructor for background components. A new
`for_owner(owner_id)` returns a bound factory. API dependencies take the claims, call
`for_owner(claims.owner_id)` and yield a unit of work. A request cannot pass a different
owner.

```python
async def read_only(factory: UowFactoryDep, claims: ClaimsDep):
    async with factory.for_owner(claims.owner_id).read_only() as uow:
        yield uow
```

The root factory is created with `owner_id=None`; calling it without an owner raises a
clear error rather than silently using a default.

## Admin

- `require_admin` dependency checks `owner.role is ADMIN` after loading the row.
- Admin routes live under `/api/v1/admin/*` and are excluded from tenant-scoped
  repositories.
- The last admin cannot be demoted or deleted.
- Every admin mutation writes an `audit_log` row with `actor=owner_id` and the target.

## Isolation tests

- Metadata test: every model with `owner_id` is in the scoped list; every repository that
  touches it inherits `OwnerScopedRepository`.
- AST test: no scoped repository calls `select()` directly on a scoped model.
- API test: tenant A requests tenant B's trade id, account id and channel id; all return
 404, never 403 with existence leaked.
- WebSocket test: a token for A never receives B's event.
- Outbox test: a message for B is delivered only to B's chat id.

## Migration

Add columns to `owner`, create `telegram_session`, and backfill existing rows to `USER`
with a trial or an admin row for the configured legacy owner. The original single-owner
data is not imported into v1 automatically; a documented import script can do it later.
