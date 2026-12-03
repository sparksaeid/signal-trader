# Verification - Platform v1

**Feature**: `001-platform-v1`
**Updated**: 2026-12-03

## Automated evidence

| Check | Command | Result | Notes |
|---|---|---|---|
| Unit suite | `pytest tests/unit` | pass | 1500 cases; schema, scoping, auth, entitlements, Telegram login state machine, parser, risk, sizing, hub isolation |
| Integration suite | `pytest tests/integration` against disposable PostgreSQL 16 | pass | 452 cases; trading core, tenancy, admin routes, billing gate, migration parity, hosted bridge protocol |
| Ruff | `ruff check src tests scripts alembic` | pass | |
| Ruff format | `ruff format --check src tests scripts alembic` | pass | |
| Mypy | `mypy src` | pass | |
| Alembic upgrade | `alembic upgrade head` on empty PostgreSQL | pass | revision `a1b2c3d4e5f6` from a dropped and recreated database |
| Frontend typecheck | `npm run build` (`tsc -b`) | pass | |
| Frontend tests | `npm test` | pass | 27 files, 355 cases |
| Docker image | `docker build -f docker/Dockerfile .` | blocked | Docker Hub returns 403 in this environment; the CI `docker` job builds the same file |
| Bridge worker | manual on a Wine host | pending | needs a prepared MT5 prefix and an Aron demo account |

### What the suite pins down

- Two tenants never see each other's rows, sockets or outbox messages.
- A user with no subscription, an expired one or a suspended one cannot open a
  new entry, and the signal records `subscription_inactive`.
- An open position keeps its stop after the subscription ends; the bracket
  manager never asks billing.
- Plans and entitlements are `Decimal`, and `effective_status` reads the clock
  rather than trusting a stored `active`.
- MT5 sizing converts a risk budget into broker lots through tick value, then
  rounds down to the broker's step.
- The hosted bridge honours one settle per command, refuses expired commands
  and reuses a repeated result without flipping the outcome.
- A normal user is refused on every admin route; the last admin cannot demote
  themselves; a grant, suspension and reactivation are visible to the tenant's
  own next request; a plan code cannot be created twice.
- A Telegram login belongs to the user who started it, expires, runs out of
  attempts, and asks for the 2FA password exactly once.

## Manual acceptance gates

- [ ] A real Telegram account completes phone + code + optional 2FA, and only
      its enabled channels are read.
- [ ] A BingX demo signal opens an entry with its stop attached, then a ladder
      from the filled quantity; the reconciler agrees.
- [ ] A hosted MT5 demo account on Aron Groups completes a market signal and a
      pending signal with SL/TP, and a restart preserves the position.
- [ ] A suspended subscription cannot open a new trade, but an existing stop
      remains live and the position can be closed.
- [ ] An admin grant/extension is visible in the user's Mini App without a
      restart.
- [ ] A database restore into a disposable database passes the readiness probe
      and a canary login.

## Known limits at this checkpoint

- The Docker image could not be built in this environment: the registry proxy
  answers 403 for Docker Hub manifests. The Dockerfile itself has no local
  dependency; the CI workflow builds it on every push.
- The Wine agent and worker are written but not exercised here; the real
  terminal path is a manual gate and stays open.
- The in-terminal worker is Windows-only and is deliberately absent from the
  Linux test suite.
- `alembic check` still reports the enum-value CHECK constraints as present in
  the database but absent from model metadata. Every `enum_column` constrains
  values in PostgreSQL, while SQLAlchemy's `Enum(create_constraint=False)`
  declares nothing to compare against. The project's migration-parity test
  ignores constraint diffs for this reason; making the metadata declare them is
  a v1.1 cleanup and changes no behaviour.
- `trading_enabled` and `production_ready` remain false until the gates above
  have evidence.
