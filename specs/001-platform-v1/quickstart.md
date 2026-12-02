# Quickstart

**Feature**: `001-platform-v1`

## Local

```bash
uv sync
cp .env.example .env
uv run python scripts/gen_master_key.py     # paste into SST_MASTER_KEY
uv run alembic upgrade head
uv run python scripts/seed.py
uv run signal-trader
curl -s localhost:8080/api/v1/health/ready
```

`PUBLIC_BASE_URL` must be an HTTPS origin for the Telegram Mini App. In
development, run `cloudflared tunnel --url http://localhost:8080`, set the tunnel
URL in `.env`, and register it with BotFather.

## Two tenants, by hand

```bash
# 1. open the Mini App as two different Telegram users
# 2. each user gets a trial and an owner row
# 3. an admin (ADMIN_TELEGRAM_IDS) grants a plan:
curl -X POST localhost:8080/api/v1/admin/subscriptions \
  -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"owner_id":2,"plan_code":"monthly","action":"GRANT","note":"manual"}'
```

## Hosted MT5

1. Prepare a Wine prefix with MT5 and Windows Python + `MetaTrader5`; see
   [bridge/README.md](../bridge/README.md).
2. Set `ST_CORE_URL`, `ST_BRIDGE_TOKEN`, `MT5_ROOT`, `MT5_TERMINAL`,
   `MT5_PYTHON`.
3. Run `python3 bridge/agent.py` on the host.
4. In the Mini App, Settings -> Account and access -> Add MetaTrader 5, enter the
   login, password and server.
5. The agent provisions the prefix, starts the terminal and worker, and the link
   becomes `CONNECTED`.

## Tests

```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy src
uv run pytest tests/unit
TEST_DATABASE_URL=postgresql+asyncpg://signal:testpass@127.0.0.1:5432/signal_trader_test \
  uv run pytest tests/integration
cd miniapp && npm test && npm run build
```
