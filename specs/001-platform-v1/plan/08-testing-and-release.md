# Plan 08 - Testing and release

**Feature**: `001-platform-v1`

## Test layers

| Layer | Scope | Command |
|---|---|---|
| Unit | domain, parsers, policies, sizing, entitlement | `pytest tests/unit` |
| Contract | every `ExchangeAdapter`, including fake MT5 | `pytest tests/contract` |
| Integration | repositories, UoW, migrations, bridge queue | `pytest tests/integration` (disposable DB) |
| API | auth, tenancy isolation, admin, subscription gates | `pytest tests/api` |
| Frontend | components, adapters, i18n, build | `npm --prefix miniapp test` |
| Smoke | image, readiness, migration from empty | `scripts/smoke.sh` |

## Required tests for this feature

- `test_owner_scoping.py` extended to every new table and repository.
- `test_auth_multitenant.py`: two Telegram ids, two users, separate tokens; a suspended
  user is refused; an admin-only route is refused for a user.
- `test_subscription_gate.py`: expired, suspended, trial, active; entries denied,
  protective operations allowed.
- `test_telegram_session_crypto.py`: round-trip, wrong AAD fails, revoked session is not
  decrypted.
- `test_bridge_protocol.py`: provision, poll, result, idempotent repeat,
  timeout -> unknown, stale link denies entries.
- `test_mt5_sizing.py`: lot math, tick value, min/step/max, zero-lot denial.
- `test_hub_isolation.py`: A's event never reaches B.
- `test_outbox_routing.py`: message goes to the owner's chat only.

## Release gates

1. All unit, contract, integration, API and frontend tests pass.
2. `ruff` and `mypy` pass.
3. `alembic upgrade head` from empty and a downgrade smoke check.
4. Docker image builds and reports ready with a disposable database.
5. Manual demo acceptance:
   - a real Telegram login and channel read;
   - a BingX demo signal with entry, stop and one target;
   - an MT5 demo signal on an Aron Groups account with a stop and one target;
   - a suspended tenant cannot open a new trade but its stop stays live;
   - an admin grant/extension is visible to the user.
6. Secret scan and dependency audit reviewed; no high/critical finding unresolved.
7. `DECISIONS.md`, `RUNBOOK.md`, `.env.example` and `specs/state.json` match the code.

## Versioning and Git

- `1.0.0` is tagged only after all gates pass.
- Small, coherent commits; no generated caches or secrets.
- Release notes list evidence and open gates separately.
- The original source project is never committed here.
