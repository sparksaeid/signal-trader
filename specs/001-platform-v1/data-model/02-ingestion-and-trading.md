# Data model 02 - Ingestion and trading

**Feature**: `001-platform-v1`

The existing tables and constraints are retained. The following points matter for
multi-tenancy.

## Ingestion

- `channel.owner_id` and `unique(owner_id, tg_chat_id)` are already correct.
- `raw_message` unique `(tg_chat_id, tg_message_id, edit_revision)` is global. Two tenants
  watching the same channel would collide. Add `owner_id` to the unique key:
  `(owner_id, tg_chat_id, tg_message_id, edit_revision)`.
- `parsed_signal` and `signal_target` are owner-scoped.
- `channel.parser_hints` may contain per-channel examples; it is tenant data.

## Trading

- `trade` unique slots already include `exchange_account_id`, which belongs to one owner.
  Keep `uq_trade_open_slot` and the rung uniqueness; add `owner_id` to the index only if a
  query plan shows it is needed.
- `exchange_order.client_order_id` is minted per trade; the trade id is globally unique,
  so no collision.
- `daily_stat` is owner-scoped and keyed by date/account; keep.
- `notification_outbox` carries `owner_id`; the dispatcher uses it for routing. Add
  `dedupe_key` behavior unchanged.

## New account columns

`exchange_account`:

- `venue_kind` enum `CRYPTO_PERP`/`MT5`, default `CRYPTO_PERP`.
- `instrument_kind` enum `CRYPTO_PERP`/`FOREX`/`METAL`/`INDEX`, nullable; the adapter
  reports the actual instruments.
- The existing `exchange_code` enum gains `MT5`.

An MT5 account has `api_key_ct`, `api_secret_ct` and `api_passphrase_ct` NULL. Its
credential is the `mt5_link` token hash.

## Risk profile

Existing `risk_profile` is owner-scoped. Add:

- `max_lot` numeric(18,4) nullable, for MT5 accounts.
- `account_currency` text nullable, display only; the bridge worker is authoritative.

No new sizing column is required; the planner uses the instrument kind.

## Trade plan snapshot

`trade.risk_profile_snapshot` already stores the plan as JSON. Add the MT5 fields to the
snapshot and version the shape with `snapshot_version=2`; readers tolerate missing keys.

## Retention

- Raw messages: 90 days (configurable), except messages linked to a trade.
- Notifications: 30 days after delivery.
- Audit: 1 year.
- Telegram session errors: overwritten on the next successful connection.
A retention job is a v1.1 item; v1 documents the policy and does not delete trading rows.
