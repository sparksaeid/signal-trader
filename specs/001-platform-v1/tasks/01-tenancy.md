# Tasks 01 - Tenancy, identity and admin

**Feature**: `001-platform-v1`

- [x] T101 Add `Role`, `UserStatus` and `SubscriptionStatus` enums with stable values.
- [x] T102 Add `owner` columns: role, status, last_seen_at, photo_url, trial fields.
- [x] T103 Add `subscription_plan`, `subscription`, `payment` models and constraints.
- [x] T104 Add `telegram_session` model with encrypted session and partial unique index.
- [x] T105 Add `mt5_link`, `mt5_command`, `mt5_event` models.
- [x] T106 Write Alembic revision for all additive schema changes.
- [x] T107 Add `UnitOfWorkFactory.for_owner()` and make the root factory ownerless.
- [x] T108 Make API read/write dependencies resolve the owner from JWT claims.
- [x] T109 Rewrite auth to upsert any Telegram user, assign trial/admin, return entitlements.
- [x] T110 Add `require_admin` and the admin routers for users, plans, subscriptions and payments.
- [x] T111 Add subscription repository, entitlement service and reaper.
- [x] T112 Add tests: two-tenant isolation, admin refusal, last-admin protection.
