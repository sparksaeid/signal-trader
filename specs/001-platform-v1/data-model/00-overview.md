# Data model 00 - Overview

**Feature**: `001-platform-v1`

All tenant-owned tables carry `owner_id BIGINT NOT NULL` with a foreign key to `owner.id`
and an index. The existing repository base enforces the filter; new repositories must
inherit it.

## Identity and access

| Table | Tenant-scoped | Purpose |
|---|---|---|
| `owner` | no (is the tenant) | user, role, status, trial fields |
| `telegram_session` | yes | encrypted Telethon session per user |
| `subscription_plan` | no | plan catalog |
| `subscription` | yes | a user's access period and status |
| `payment` | yes | manual payment record |
| `audit_log` | yes | actor, action, entity, before/after |

## Ingestion and trading

Existing tables retained: `channel`, `channel_account_routing`, `raw_message`,
`parsed_signal`, `signal_target`, `risk_profile`, `owner_defaults`, `trade`,
`exchange_order`, `fill`, `daily_stat`, `daily_counter`, `notification_outbox`,
`bot_dialog_state`, `idempotency`, `system_state`.

New columns:

- `owner.role`, `owner.status`, `owner.last_seen_at`, `owner.photo_url`,
  `owner.trial_started_at`, `owner.trial_ends_at`.
- `trade.venue_kind` (nullable; derived from the account when null).
- `exchange_account.venue_kind` (default `CRYPTO_PERP`).

## Venues and MT5

| Table | Tenant-scoped | Purpose |
|---|---|---|
| `mt5_link` | yes | one MT5 connector per account; binding, terminal state, health |
| `mt5_command` | yes | outbound command journal and idempotency |
| `mt5_event` | yes | inbound results, deals, position snapshots |

`mt5_link.mode` is `HOSTED` in v1 (a platform Wine terminal). `METAAPI` is the future
value. `password_ct` is the encrypted trading password for a hosted account; the
user-facing API never returns it.

## Conventions

- Money: `NUMERIC(24,8)`, quantity: `NUMERIC(38,18)`.
- Timestamps: timezone-aware UTC, server default `now()`.
- Enums are PostgreSQL enums with stable values; a new value uses `ALTER TYPE ... ADD VALUE`.
- Every unique constraint that protects a race is named and documented.
- No `Float` in any money column; a metadata test enforces it.

## Entity relationships

```
owner 1---1 telegram_session
owner 1---N subscription ---1 subscription_plan
owner 1---N payment
owner 1---N exchange_account 1---N balance_snapshot
owner 1---N exchange_account 1---0..1 mt5_link 1---N mt5_command
owner 1---N channel 1---N channel_account_routing
owner 1---N raw_message ---1 parsed_signal ---N trade ---N exchange_order
```
