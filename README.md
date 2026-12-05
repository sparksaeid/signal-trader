# Signal Trader

A multi-tenant Telegram signal-execution service for **BingX USDT-M perpetual
futures** and **MetaTrader 5 brokers** (including Aron Groups). Subscribers
connect their own Telegram account, choose channels, connect trading accounts,
set risk rules and arm execution from a Telegram Mini App.

The trading core is inherited from the original single-owner bot: pure
`Decimal` risk sizing, venue-held stops, a sequential take-profit ladder, intent
before send, reconciliation and a bilingual Mini App. This repository turns it
into a platform that can serve many users without changing those rules.

## Status

Version 1.0.1 is the current patch release; 1.0.0 was the first product release.
The trading path, multi-tenant identity, subscriptions, per-user Telegram
ingestion, the hosted MT5 bridge and the Mini App access surface are
implemented. What is **not** claimed is runtime acceptance on live money: `TRADING__LIVE_ENABLED` and
`specs/state.json:trading_enabled` stay false until the demo gates in
[verification](specs/001-platform-v1/verification.md) have evidence. Real-money
trading is explicitly out of scope for v1.

See [CHANGELOG.md](CHANGELOG.md) for what shipped and
[the specification](specs/001-platform-v1/spec.md) for the behavior it promises.

## Architecture

```
Telegram Mini App  ->  FastAPI (auth, admin, subscriptions, EA-free bridge API)
                         |
                         +-- PostgreSQL (tenant rows, outbox, sessions, commands)
                         +-- platform services (bot notifications, WebSocket hub)
                         +-- TenantRuntime(owner) -> parser -> planner -> executor
                         |        adapter pool -> BingX (ccxt) / MT5 bridge
                         |        reconciler, watchdog, bracket, closer
                         |
Hosted Wine host   ->  bridge agent -> one MT5 terminal + worker per account
```

- **One deployment, many tenants.** Every tenant row carries `owner_id` and every
  repository is owner-scoped. See [tenancy](specs/001-platform-v1/contracts/tenancy.md).
- **Each user's own Telegram session.** Telethon session strings are encrypted at
  rest and supervised one listener per active user. See
  [ingestion](specs/001-platform-v1/plan/02-telegram-ingestion.md).
- **MT5 is hosted, not an EA.** The platform runs a Wine terminal and a worker per
  account; the worker uses the official `MetaTrader5` package. See
  [hosted bridge](specs/001-platform-v1/plan/04-mt5-hosted-bridge.md) and
  [bridge/README.md](bridge/README.md).
- **Billing gates entries, never protection.** An expired subscription stops new
  trades; existing stops remain with the venue.

## Quick start

```bash
uv sync
cp .env.example .env
uv run python scripts/gen_master_key.py        # paste into SST_MASTER_KEY
uv run alembic upgrade head
uv run python scripts/seed.py
uv run signal-trader
curl localhost:8080/api/v1/health/ready
```

Mini App during development:

```bash
cd miniapp && npm ci && npm run dev
cloudflared tunnel --url http://localhost:8080
```

Set `DEV_VITE_PROXY=http://localhost:5173` and `PUBLIC_BASE_URL` to the tunnel
URL, then register that URL with BotFather (`/newapp`). One origin serves the API,
the WebSocket and the bundle, so there is no CORS to configure.

## Docker

```bash
docker compose -f docker/compose.yml up --build
```

The app container runs migrations on start and serves the built Mini App from the
same origin. The MT5 bridge is a separate host because it needs Wine and one
terminal per account; see [bridge/README.md](bridge/README.md).

## Tests

```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy src
uv run pytest tests/unit
TEST_DATABASE_URL=postgresql+asyncpg://signal:testpass@localhost:5432/signal_trader_test \
  uv run pytest tests/integration
cd miniapp && npm test && npm run build
```

Integration tests build the schema from metadata and roll every case back; they
never touch the development database.

## Documentation

- [AGENTS.md](AGENTS.md) - the entry contract for any agent or harness
- [constitution](.specify/memory/constitution.md) - durable engineering policy
- [specification](specs/001-platform-v1/spec.md) - v1 behavior and acceptance
- [plan](specs/001-platform-v1/plan/00-system-context.md) - architecture in small files
- [contracts](specs/001-platform-v1/contracts/tenancy.md) - tenancy, auth, Telegram, bridge, billing, trading
- [tasks](specs/001-platform-v1/tasks/00-foundation.md) - the executable work list
- [DECISIONS.md](DECISIONS.md) - architecture decisions and their costs
- [CHANGELOG.md](CHANGELOG.md) - what shipped in each release
- [RUNBOOK.md](RUNBOOK.md) - operating, deploying and recovering

## Ground rules

1. Money is `Decimal`; columns are `NUMERIC`. A float in the money path is a bug.
2. Rounding is direction-aware: a stop never widens.
3. One risk budget per position, then split across entries and targets.
4. No naked positions; the stop travels with the entry where the venue supports it.
5. Record intent before ordering; an ambiguous result is reconciled, never resent.
6. Gates fail closed.
7. Only `src/net/` builds HTTP clients.
8. No blocking I/O on the event loop.
9. Alembic migrations only - never `create_all`, never `drop_all`.
10. Secrets never enter the repo or the logs.
11. A subscription gate never removes protection.
12. Tenant isolation is enforced by repositories and tests, not by a remembered
    `WHERE owner_id = ...`.
