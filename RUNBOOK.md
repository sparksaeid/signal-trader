# Signal Trader runbook

Operating the multi-tenant platform: deploy, daily checks, admin tasks, MT5 bridge,
backups and common failures. Commands assume the repository is at `/opt/signal-trader`
and the service is managed by systemd or Compose.

## 1. What runs

| Piece | Where | Purpose |
|---|---|---|
| `signal-trader` | Linux, Docker or systemd | API, bot, WebSocket, tenant runtimes |
| PostgreSQL | same host or managed | tenant rows, outbox, sessions, commands |
| `bridge/agent.py` | Wine host | one MT5 terminal + worker per account |
| Caddy/Traefik | edge | TLS and the public HTTPS origin |

The Mini App and the API share one origin. The MT5 bridge only makes outbound
HTTPS calls; it opens no inbound port.

## 2. First deploy

```bash
git clone <repo> /opt/signal-trader
cd /opt/signal-trader
cp .env.example .env
# fill DATABASE__URL, SST_MASTER_KEY, JWT_SECRET, TELEGRAM_*, PUBLIC_BASE_URL,
# BRIDGE_TOKEN, ADMIN_TELEGRAM_IDS
uv sync
uv run alembic upgrade head
uv run python scripts/seed.py
uv run signal-trader
```

Set `PUBLIC_BASE_URL` to the HTTPS origin and register it with BotFather
(`/newapp`). The bot's menu button is set at startup when the origin is HTTPS.

Docker:

```bash
docker compose -f docker/compose.yml up --build -d
docker compose -f docker/compose.yml logs -f app
```

## 3. Daily checks

```bash
curl -fsS https://<host>/api/v1/health/ready
curl -fsS http://127.0.0.1:9090/metrics | head
docker compose -f docker/compose.yml ps
```

- `ready` must be `ready`; `missing_env` names anything absent.
- The event-loop lag alarm, Sentry and the dead-man's-switch ping are the
  out-of-band checks. Verify the ping is configured (`MONITORING__PING_URL`).
- A tenant with no running runtime shows in the admin health list. Common
  causes: expired subscription, no connected Telegram session, no enabled
  account, or `MAX_ACTIVE_TENANTS` reached.

## 4. Admin tasks

All admin routes require an `ADMIN` user. The first matching id in
`ADMIN_TELEGRAM_IDS` is promoted at login and audited.

```bash
# list users
curl -H "Authorization: Bearer $TOKEN" https://<host>/api/v1/admin/users

# grant a month
curl -X POST https://<host>/api/v1/admin/subscriptions \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"owner_id":12,"plan_code":"monthly","action":"GRANT","note":"manual"}'

# suspend
... -d '{"owner_id":12,"plan_code":"monthly","action":"SUSPEND","note":"chargeback"}'

# record a payment (does not grant access by itself)
curl -X POST https://<host>/api/v1/admin/payments \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"owner_id":12,"amount":"29","currency":"USD","method":"MANUAL","reference":"..."}'
```

The last active admin cannot be demoted or deleted.

## 5. Telegram sessions

A user connects from Settings -> Account and access -> Telegram. The server sends
the code, verifies it and stores the encrypted `StringSession`.

- `ERROR`: three consecutive connection failures. Ask the user to reconnect.
- `DELETE /api/v1/telegram/session`: revokes and stops the listener; history stays.
- A revoked session is never decrypted again; a stolen dump cannot use it.

If a user reports "no signals", check in this order: session `connected` -> channel
enabled -> channel routed to a trading account -> arm on -> subscription active.

## 6. Hosted MT5 bridge

The bridge is a separate Wine host.

```bash
export ST_CORE_URL=https://<host>
export ST_BRIDGE_TOKEN='<same value as .env>'
export MT5_ROOT=/srv/signal-trader/mt5
export MT5_TERMINAL='drive_c/Program Files/MetaTrader 5/terminal64.exe'
export MT5_PYTHON='drive_c/Python311/python.exe'
export MT5_WORKER_SOURCE=/opt/signal-trader/bridge/worker.py
python3 /opt/signal-trader/bridge/agent.py
```

- One prefix per account under `MT5_ROOT/link-<id>`.
- The agent provisions credentials through the bridge API and starts the terminal
  and worker. The worker deletes the config after `mt5.initialize`.
- `DEGRADED`: terminal/worker exited repeatedly. Check `terminal.log` and
  `worker.log` in the prefix. Protection remains with the broker.
- `MT5_MAX_HOSTED_ACCOUNTS` bounds a host. Add a second host with the same
  `BRIDGE_TOKEN` when full.
- A netting account is refused; use a hedging account.
- v1 supports one TP per MT5 position. The plan's first target is attached; the
  rest are reported as unsupported.

## 7. Backups and restore

```bash
pg_dump -Fc "$DATABASE_URL" > /var/backups/signal-trader/$(date +%F).dump
sha256sum /var/backups/signal-trader/$(date +%F).dump
```

- Keep the dump and `SST_MASTER_KEY` separately; a dump without the key cannot
  decrypt exchange keys, Telegram sessions or MT5 passwords.
- Retain at least 14 daily and 8 weekly copies off-host.
- Restore exercise, quarterly:

```bash
createdb signal_trader_restore
pg_restore -d signal_trader_restore /var/backups/signal-trader/<date>.dump
DATABASE__URL=postgresql+asyncpg://.../signal_trader_restore uv run alembic current
```

Then start a canary instance against the restored database and check
`/health/ready` and one login. Never restore over production without a fresh dump.

## 8. Incidents

### Kill switch is engaged

`GET /api/v1/system/state`; the reason and `engaged_by` are in the row and the
audit. `/resume` (bot) or the hold control in the Mini App releases it. Positions
are not closed by the kill switch; their venue stops remain.

### A tenant's positions are unprotected

The watchdog escalates `PROTECTION_FAILED`. Do not restart blindly. Check the
adapter health and the venue's open orders; place or restore the stop first, then
repair the bracket. The system never simulates a stop.

### MT5 bridge is down

The link is `DEGRADED`; new entries on that account are denied. Existing SL/TP sit
at the broker. Restart the agent; if the terminal cannot log in, check the broker's
server status and the encrypted credential (re-add the account if the password
changed).

### Database is behind the code

The process refuses to trade and logs `SchemaOutOfDateError`. Run
`alembic upgrade head`, then restart. Never use `create_all`.

### Telegram session floods

Stop the tenant listener (`DELETE /api/v1/telegram/session`), let the flood window
pass, then reconnect. Never retry a code automatically.

## 9. Release

Versions follow SemVer 2.0.0. Patch releases are compatible fixes, minor
releases add a capability, and major releases break a public contract. `v1.0.0`
is the baseline; `v1.1.0` added venue-aware gates and the MT5 pending path;
`v1.1.1` fixed the execution outage; `v1.2.0` simplified the gates and made
the defaults venue-sized; `v1.2.1` restores the full MT5 take-profit ladder and
tightens the forex cost buffer; `v1.2.2` prices broker closes from the
terminal's deal history and repairs the cancel/fill race; `v1.2.3` announces
every take-profit rung, stops trailing a flat position, and takes a signal after
its first target was reached by dropping the passed rungs; `v1.3.0` refuses a
fully passed ladder by default and offers the "enter with no target" switch;
`v1.4.0` supplies a venue-aware default stop/target when the signal has none;
`v1.4.1` shows the routed venue's symbol on signal cards; `v1.4.2` reports why
a hosted MT5 account cannot start instead of timing out with a generic conflict;
`v1.4.3` corrects the startup zero on the MT5 balance card; `v1.4.4` syncs the
broker's full symbol list and maps WTI crude, so a new MT5 account can resolve
the signals it receives; `v1.4.5` reads a broker card as `XAUUSD`/`WTIUSD` and
keeps MT5's own unrealized profit instead of re-deriving it from lots; `v1.4.6`
keys each position's live P&L by trade id and allows a single take-profit target;
`v1.4.7` treats a funded MT5 balance as usable when the terminal reports zero
equity, and opens a channel's Advanced gates so the daily loss cap is visible;
`v1.4.8` stops a zero live tick value from mislabelling a valid stop as
wrong-side and names the real sizing/spec refusal; `v1.4.9` stops a bare index
matching a longer bond symbol and waits longer for a newly selected symbol's
first quote; `v1.4.10` excludes symbols this account cannot trade and carries
the live tick value from the ping to sizing; `v1.4.11` names a symbol with no
live quote as `no_market_price` instead of an exchange outage; `v1.4.12` selects
an MT5 symbol before reading its info, retries selection during the first-quote
wait, and reports why a ping had no price; `v1.4.13` requires a connected MT5
terminal and matching account before attaching and reports the real terminal
connection in heartbeats and pings; `v1.4.14` converts non-USD MT5 notionals
through the broker tick value, exposes the margin-utilization cap on the gates
sheet, and enables AutoTrading in every cloned prefix before the terminal
starts; `v1.4.15` maps Nasdaq 100 and S&P 500 signal names to the broker's
`NDXUSD.` / `SPXUSD.` symbols; `v1.4.16` sends a near-market limit/stop entry
as a market order when it is inside the broker's minimum stops distance.
`trading_enabled` and `production_ready` stay false until the manual gates have
evidence, regardless of the code version. On 2026-12-09 the owner explicitly
overrode this: both are true, the runtime live gate is on and the tenant is
armed. The restore exercise and the first live-account session remain open and
are recorded in `verification.md`; treat the flags as the owner's decision, not
as live-money evidence.

1. Choose the next version and update it in `pyproject.toml`, `src/__init__.py`
   and `miniapp/package.json` (`npm version X.Y.Z --no-git-tag-version`).
2. Move the `Unreleased` section in `CHANGELOG.md` to `[X.Y.Z] - YYYY-MM-DD`,
   update `specs/state.json`, and refresh the current feature's `verification.md`.
3. Run the release qualification:

```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy src
TEST_DATABASE_URL=... uv run pytest
npm --prefix miniapp ci
npm --prefix miniapp run format:check && npm --prefix miniapp run lint
npm --prefix miniapp run typecheck && npm --prefix miniapp test
npm --prefix miniapp run build
docker compose -f docker/compose.yml build
```

4. Commit `chore(release): vX.Y.Z`, create an annotated tag, push `main` and the
   tag, and publish the GitHub release:

```bash
git tag -a vX.Y.Z -m "Signal Trader vX.Y.Z"
git push origin main --tags
gh release create vX.Y.Z --title "Signal Trader vX.Y.Z" --notes-file <notes>
```

5. Sync the VPS from the same tag and rebuild. The VPS uses a read-only deploy
   key and tracks `main`; the release tag must point at the deployed commit.

```bash
git fetch origin --tags
git merge --ff-only origin/main
docker compose --env-file .env -f docker/compose.yml build app
docker compose --env-file .env -f docker/compose.yml up -d app
curl -fsS http://localhost:8080/api/v1/health/ready
```

Record the tag, commit, image digest and readiness body in the release ticket.
Never move a published tag; ship a new patch instead. Enforced branch
protection on a private repository needs GitHub Pro; until the account is
upgraded (or the repository is made public with the owner's approval), the PR
and green-CI steps are a process requirement rather than a GitHub setting.
