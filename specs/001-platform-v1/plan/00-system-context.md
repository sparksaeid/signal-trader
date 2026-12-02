# Plan 00 - System context

**Feature**: `001-platform-v1`

## Goal

Ship Signal Trader 1.0.0: a multi-tenant deployment of the proven single-owner trading
core, with per-user Telegram ingestion, BingX and MetaTrader 5 execution, manual
subscriptions and the existing Mini App experience.

## Context diagram

```
Telegram user
   |  Mini App (initData -> JWT)
   v
FastAPI  ---- PostgreSQL (tenant rows, outbox, audit, sessions)
   |  \
   |   \-- WebSocket (per-tenant stream)
   |
   +--> Platform services
   |      auth, admin, plans, subscriptions, health, metrics
   |
   +--> TenantRuntime(owner A)
   |      Telegram listener -> parser -> planner -> executor
   |      adapter pool -> BingX (ccxt) / MT5 bridge (HTTPS)
   |      reconciler, watchdog, bracket, closer, outbox -> bot
   |
   +--> TenantRuntime(owner B) ...
   |
   +--> aiogram bot (one process, many users)

Hosted Wine bridge
   |  bridge worker (HTTPS poll), one per account
   v
bridge API  <-- command queue --  MT5 adapter
```

## Runtime roles

The v1 process runs `api`, `worker` and `bot` in one asyncio supervisor. The composition
root exposes a `role` setting so the same image can later run them separately:

- `all` (default): everything.
- `api`: HTTP, WebSocket, auth, admin and bridge endpoints only.
- `worker`: tenant runtimes, outbox, scheduler.
- `bot`: aiogram polling/webhook.

The split is documented but not required for v1; the contract between roles is the
database, not an in-process call.

## Data flow for one signal

1. A per-user Telethon listener receives a channel message and inserts a `raw_message`
   row with the tenant id and a unique `(tg_chat_id, tg_message_id, edit_revision)`.
2. The tenant parse worker extracts a `SignalIntent`, records a `parsed_signal`.
3. The routing resolver picks the tenant's accounts and risk profile.
4. The planner evaluates gates and returns a `TradePlan` or a denial.
5. The executor commits the order intent with client order ids, then calls the adapter.
6. BingX returns an ack; the ladder is placed from the filled quantity. The MT5 adapter
   enqueues commands and waits for the bridge worker result.
7. Fills update orders, trades, daily stats and the outbox in one transaction.
8. The outbox dispatcher sends the user's message and publishes to the user's socket.
9. The reconciler runs every 30 seconds per tenant and repairs drift.

## Boundaries

- `domain/` has no I/O and no third-party runtime dependency.
- `exchanges/` owns venue behavior; `trading/` owns the decision and the state machine.
- `api/` and `bot/` are delivery mechanisms; they never place orders directly.
- `runtime/` is the only composition root.
- `db/` is the only place that knows SQL.

## Constitution check

- Tenant isolation: `owner_id` on every tenant table, scoped repositories, tests.
- Financial correctness: existing Decimal money and intent-before-send retained.
- Provider neutrality: MT5 is another adapter, not a branch in the executor.
- Evidence: verification.md lists every release gate.
