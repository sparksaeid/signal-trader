# Plan 09 - Migration from the single-owner source

**Feature**: `001-platform-v1`

## Principle

The source project is read-only reference. This repository reuses its proven modules
with a new tenant composition root; it does not import its Git history, database or
secrets. The schema evolves through Alembic, never `create_all`.

## Reuse map

| Source module | v1 action |
|---|---|
| `domain/` | Reuse; add MT5 sizing and instrument kinds |
| `exchanges/` | Reuse; add `MT5Adapter`, fake bridge worker, spec fields |
| `trading/` | Reuse per tenant; no global owner assumptions |
| `parsing/` | Reuse; budget per tenant |
| `db/models` | Add tenant, subscription, session, MT5 tables |
| `db/repositories` | Add new repos; keep owner-scoped base |
| `api/` | Add auth/admin/telegram/MT5 routers; tenant-scoped deps |
| `bot/` | Multi-user security; per-user notification routing |
| `miniapp/` | Reuse design; add onboarding, subscription, admin, MT5 bridge status |
| `runtime/` | Replace single Application with Platform + TenantRuntime |
| `deploy/` | Rewrite for the new image and Compose |

## Ordered work

1. Settings and package metadata.
2. Enums and models.
3. Alembic revision and seed.
4. Repositories and `UnitOfWorkFactory.for_owner`.
5. Security: initData, JWT role, session encryption, bridge credential hashing.
6. Auth/admin/subscription/telegram/MT5 routers.
7. Tenant runtime and platform composition.
8. MT5 adapter and bridge worker.
9. Mini App screens.
10. Tests, docs, Docker, CI, release tag.

## Compatibility

The existing trading tables keep their columns. New columns are nullable or have safe
defaults so the migration is additive. A backfill script can import a single-owner
database into a chosen user; it is not part of the runtime.

## Rollback

The migration is reversible for the additive parts. Dropping the new tables loses
subscriptions and sessions, not trading history. A downgrade script is tested on a
disposable database.
