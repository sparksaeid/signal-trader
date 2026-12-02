# Plan 07 - Runtime and operations

**Feature**: `001-platform-v1`

## Composition

```
PlatformApplication
  settings, logging, scrubber, sentry, metrics
  database engine and root UnitOfWorkFactory
  API app (uvicorn)
  bot (aiogram) and outbox dispatcher
  SubscriptionReaper
  TelegramSessionSupervisor
  TenantSupervisor
    TenantRuntime(owner_id) x N
```

`TenantRuntime` owns:

- a bound `UnitOfWorkFactory`
- an `AdapterPool`
- a `UserListener` (through the session supervisor)
- parse and execution workers
- bracket, trailing, reconciler, watchdog, closer
- a per-tenant metrics label and log context

It does not own an API server or a bot. The platform's outbox dispatcher delivers for
all tenants because the outbox row already carries the owner.

## Startup order

1. Settings, logging, scrubber, Sentry, metrics.
2. Database, Alembic head check, master-key canary.
3. Subscription plans and trial plan ensure.
4. API app state wired.
5. Global outbox dispatcher.
6. Bot and webhook/polling.
7. Session supervisor and tenant supervisor.
8. Tenant runtimes start: adapters -> reconcile -> workers -> listener.
9. Subscription reaper and scheduler.

A tenant that fails to start is isolated and reported in the UI; the platform stays up.

## Configuration additions

| Variable | Default | Meaning |
|---|---|---|
| `ADMIN_TELEGRAM_IDS` | empty | Comma-separated bootstrap admins |
| `TRIAL_DAYS` | 7 | Trial length, 0 disables |
| `MAX_ACTIVE_TENANTS` | 50 | Supervised tenant runtimes |
| `TELEGRAM_MAX_SESSIONS` | 50 | Concurrent Telethon listeners |
| `MT5_COMMAND_TIMEOUT_SECONDS` | 30 | Wait for a bridge worker result |
| `MT5_LINK_STALE_SECONDS` | 90 | Heartbeat staleness |
| `BRIDGE_TOKEN` | empty | Bridge host authentication |
| `MT5_MAX_HOSTED_ACCOUNTS` | 20 | Wine host capacity |
| `SUBSCRIPTION_REAPER_SECONDS` | 60 | Expiry sweep |
| `TENANT_START_GRACE_SECONDS` | 900 | Delay before a new tenant's workers start |

## Docker

- Multi-stage image: Node builds the Mini App; Python runtime installs the app.
- One image, one Compose service in v1 (`signal-trader`), plus PostgreSQL.
- Migrations run as a one-shot service before the app.
- Caddy/Traefik is deployment-specific and documented in `deploy/`.
- The container runs as a non-root user, read-only root where possible, with `/tmp`
  tmpfs and a writable state volume only if needed.
- Healthcheck: `/api/v1/health/ready`; liveness: `/api/v1/health`.

## Observability

- Existing Prometheus metrics, loop-lag alarm, Sentry scrubber and outbox are retained.
- Add per-tenant labels only for aggregate metrics; never label a metric with a channel
  title or account key.
- Tenant start/stop, subscription changes, Telegram session errors and bridge link state
  produce structured logs and (where user-facing) notifications.

## Backup and restore

- Nightly `pg_dump` with a checksum, retained off-host by the operator.
- The master key is backed up separately; a dump without it cannot decrypt credentials.
- `RUNBOOK.md` documents a restore into a disposable database and a canary login.

## Failure policy

- A tenant runtime that fails five times is stopped and marked `DEGRADED`; its positions
  remain protected at the venue. The admin is notified.
- The global kill switch engages when a critical platform task fails, as today.
- A Telegram outage degrades ingestion, not protection.
- An bridge outage degrades one account; other accounts and tenants continue.
