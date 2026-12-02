# Verification - Platform v1

**Feature**: `001-platform-v1`
**Updated**: 2026-12-02

## Automated evidence

| Check | Command | Result | Notes |
|---|---|---|---|
| Unit suite | `pytest tests/unit` | pass | Includes schema, scoping, auth, API errors, parser, risk, sizing |
| Integration suite | `pytest tests/integration` against disposable PostgreSQL 16 | pass | 430+ cases; trading core plus the new tenant fixtures |
| Ruff | `ruff check src` | pass | |
| Mypy | `mypy src` | pass | |
| Alembic upgrade | `alembic upgrade head` on empty PostgreSQL | pass | revision `a1b2c3d4e5f6`; upgrade from all prior revisions |
| Frontend typecheck | `npm run build` (`tsc -b`) | pass | |
| Frontend tests | `npm test` | pending | run after the new access panel changes; targeted settings/english tests pass |
| Docker image | `docker compose ... up --build` | pending | image definition updated for the new entry point |
| Bridge worker | manual on a Wine host | pending | needs a prepared MT5 prefix and an Aron demo account |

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

- The frontend access panel is new and the full Vitest suite has not been rerun
  after the final template change.
- The Wine agent/worker are written but not exercised in this environment; the
  real terminal path is a manual gate.
- The in-terminal worker is Windows-only and is deliberately absent from the
  Linux test suite.
- No release tag exists yet; `trading_enabled` and `production_ready` remain
  false.
