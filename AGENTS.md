# Signal Trader agent contract

Every agent, harness and model MUST read, in this order:

1. [this file](AGENTS.md)
2. [the constitution](.specify/memory/constitution.md)
3. [the specification index](specs/README.md)
4. [current state](specs/state.json)
5. the current feature's `spec.md`, `plan/` files, `contracts/` and `tasks/` files

No earlier chat is required. Current explicit owner instructions prevail over historical
plans. Work in the repository root; do not write outside it.

## What this product is

Signal Trader is a multi-tenant Telegram signal-execution service. Subscribers connect
their own Telegram account, choose channels, connect BingX or MetaTrader 5 accounts, set
risk and arm trading. The platform executes on their accounts, holds protective orders
at the venue, and reports in a Telegram Mini App and in the bot.

Version 1 is a baseline release, not a live-money acceptance. `trading_enabled` and
`production_ready` stay false in `specs/state.json` until their gates are evidenced.

## Non-negotiable rules

- Money is `Decimal`; columns are `NUMERIC`. Never introduce `float` in the money path.
- Every tenant-owned query is owner-scoped. Never trust a tenant id from a request body.
- Commit order intent before sending. Unknown results are reconciled, never resent.
- Never store an MT5 trading password in plaintext. The hosted bridge stores it encrypted and decrypts it only while provisioning a Wine prefix.
- Never log or return exchange keys, Telegram session strings, bridge secrets or login codes.
- A subscription gate may block new entries; it must never remove protection.
- Use Spec Kit for material changes and keep code, contracts, tasks, verification and
  state synchronized.
- Do not weaken tests or guardrails to make a check pass.

## Tooling

- Python 3.11, `uv`, FastAPI, SQLAlchemy async, Alembic, PostgreSQL.
- Frontend: React + TypeScript + Vite in `miniapp/`.
- Tests: `pytest` (unit, contract, integration), Vitest.
- Lint/type: `ruff`, `mypy`.
- Containers: Docker + Compose.
- Structural exploration: use the codebase-memory MCP when available. If the native
  transport is unavailable, use its CLI. If neither is available, stop and report it;
  do not silently replace it with ad-hoc grep for architectural claims.

## Commands

```bash
uv sync
uv run alembic upgrade head
uv run python scripts/seed.py
uv run sst
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run mypy src
npm --prefix miniapp ci && npm --prefix miniapp test && npm --prefix miniapp run build
docker compose -f docker/compose.yml up --build
```

## Codebase map

```
src/
  api/            FastAPI app, routers, schemas, WebSocket hub
  bot/            aiogram commands and callbacks
  config/         settings, logging, timezones
  db/             models, repositories, unit of work
  domain/         money, risk, brackets, signal, deny codes
  exchanges/      ExchangeAdapter port, ccxt/BingX, paper, hosted MT5 bridge
  ingestion/      per-user Telethon listeners and session supervision
  notifications/  outbox, rendering, Telegram delivery
  parsing/        regex parser and LLM fallback
  reporting/      dashboard and report queries
  runtime/        composition root, tenant runtimes, supervisor
  security/       encryption, initData, JWT, log scrubbing
  trading/        planner, executor, brackets, trailing, reconciler, closer
miniapp/          React + TypeScript + Vite dashboard
specs/            Spec Kit artifacts
.specify/         templates, scripts and constitution
deploy/           deployment procedures
docker/           compose files
```

## Definition of done

A change is done when its behavior, tests, contracts, tasks, verification and state are
updated together, the relevant checks pass, and no secret or tenant data can cross a
boundary. Release notes distinguish code evidence from runtime acceptance.
