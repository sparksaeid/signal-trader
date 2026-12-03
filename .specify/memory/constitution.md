# Signal Trader Constitution

**Version**: 1.0.0 | **Ratified**: 2026-12-02 | **Last Amended**: 2026-12-02

This document is the durable policy for Signal Trader. Every agent, harness and model
reads it together with `AGENTS.md`, `specs/README.md` and `specs/state.json` before
changing the product. Current explicit owner instructions prevail over historical text.

## Core principles

### I. Owner intent and explicit specifications

Every material change traces to an owner requirement, an accepted clarification or a
documented defect. User outcomes and acceptance scenarios are written before an
implementation plan. Material trading, billing and security ambiguity is clarified with
the owner; routine implementation choices are not escalated.

Specifications are the active reference. Code, contracts, schemas, types, tasks,
verification and state are synchronized in the same change. A checked box without
evidence is not completion.

### II. Tenant isolation is structural

Every tenant-owned row carries `owner_id`. Repositories receive an owner and build every
query through the owner-scoped statement constructor. Tests walk the model metadata and
the repository AST so a missing filter fails the build. An administrative query is the
only exception and must be explicit, audited and tested.

Authentication resolves a Telegram identity to one user row. A request never chooses a
tenant from a body field, a channel id or a query parameter. WebSocket subscriptions,
notification delivery, cached marks and adapter pools are all keyed by tenant.

### III. Financial correctness and accountable execution

Money, quantities, prices and P&L use `Decimal` end to end; database columns are
`NUMERIC`. A float in the money path is a defect. Rounding is direction-aware: a stop
never widens, a position never exceeds its risk budget.

An order intent and its client id are committed before the request leaves the process.
An ambiguous result is recorded as unknown and reconciled, never blindly resent. The
venue holds every protective order; a stop that depends on this process being alive is
not a stop. Bracket legs stay sequential unless a measured venue guarantee justifies
otherwise.

Risk is budgeted once per position, then split across entries and targets. One planner is
the only sizing path; dry-run, live execution and MT5 sizing call the same pure domain
functions.

### IV. Provider ports and one causal path

Trading code depends on our `ExchangeAdapter` port, never on a vendor SDK. BingX is
implemented through ccxt behind that port. MetaTrader 5 is implemented through the hosted
Wine bridge behind the same port. A new venue is a new adapter and a contract suite, not a
branch in the executor.

The MT5 bridge is a platform service: one Wine prefix and one worker per account, using the
official `MetaTrader5` package. There is no EA. The worker polls the core, executes locally
and reports results. The platform stores the MT5 login and an encrypted trading password
because it owns the terminal; the password is decrypted only for provisioning and never
logged. Commands carry idempotency keys and a monotonic sequence so a retry cannot open a
second position.

The domain is deterministic and has no network, database, clock or environment effects.
Live, simulator and dry-run paths share it.

### V. Secrets, privacy and least privilege

Exchange keys, Telegram session strings and bridge secrets are encrypted at rest with the
master key and are never returned to a client or written to logs. The MT5 password is
encrypted with row-bound AAD and decrypted only inside the bridge provisioning call. Logs
pass through the scrubber. The Telegram bot refuses unauthorized users before any state
change. Admin capability is a role checked on the server, never a hidden tab.

Telegram login codes and 2FA passwords are handled in memory, never persisted and never
logged. A revoked session is unusable even if a database backup leaks.

Public endpoints are rate limited. The bridge secret is a deployment secret, compared in
constant time and never given to a browser. Health and metrics endpoints expose no tenant
data on the public origin.

### VI. Subscriptions gate access, never protection

An inactive subscription stops new entries and moves the tenant's UI to read-only. It
does not cancel protective orders, close positions or stop reconciliation. Existing
positions keep being managed and reported.

Subscription status is derived from an explicit subscription row plus an audited manual
payment or admin action. There is no implicit "active" default. An admin can grant,
extend, suspend or revoke access; every change is audited.

### VII. Evidence before completion

Code, a passing unit test, a built image and an accepted runtime are different evidence.
Report the exact verification scope and every open gate. Never weaken an assertion,
timeout or guard to obtain a pass. Integration tests use a disposable database only.

The v1 release gate requires: backend tests, migration upgrade from an empty database,
frontend tests and build, a Docker image smoke test, and a documented manual acceptance
script for Telegram login, BingX demo and the hosted MT5 bridge demo account. Real-money
trading is out of scope for the v1 release.

### VIII. Operability and portability

One command starts the development stack. One Docker Compose file starts the production
stack. Configuration is environment-driven and documented in `.env.example`. Migrations
run before the API starts. Health/readiness endpoints fail closed.

Any harness or model must be able to start from `AGENTS.md`, `specs/README.md`,
`specs/state.json` and the current feature artifacts without earlier chat history.
Machine-local paths do not appear in tracked files.

## Product and architecture constraints

Signal Trader is a multi-tenant signal-execution service. Each subscriber authenticates
through the Telegram Mini App, connects their own Telegram account, chooses signal
channels, connects exchange or MT5 accounts, sets risk, and arms trading. The platform
executes on the subscriber's accounts and reports every event in the app and in Telegram.

The v1 venue set is BingX USDT-M perpetual futures (ccxt) and MetaTrader 5 brokers,
including Aron Groups, through a platform-hosted Wine terminal and bridge worker. The UI
keeps the established visual language, Persian-first bilingual copy, RTL support and the
existing five-tab structure.

The runtime is a single asyncio process per deployment in v1, with tenant runtimes
supervised inside it. The architecture must allow splitting the API, worker and connector
roles into separate containers without changing domain or adapter contracts.

## Development workflow and quality gates

Material work follows Spec Kit: constitution -> specify -> clarify -> plan -> tasks ->
analyze -> implement -> converge. The feature plan is split into small files; no single
specification file is a dumping ground.

Required checks before a release:

- `ruff check`, `ruff format --check`, `mypy src`
- `pytest` unit and contract suites
- integration suite against a disposable PostgreSQL database
- `alembic upgrade head` from an empty database and `alembic downgrade base` smoke check
- frontend `npm test` and `npm run build`
- Docker image build and `/api/v1/health/ready` smoke test
- secret scan and dependency audit

## Governance

Amendments state the reason, affected requirements and migration/verification impact.
Versions are semantic: major for incompatible principles, minor for added principles,
patch for clarification. Every plan includes a constitution check. Exceptions require
explicit owner authority and are recorded in the feature's research or verification file.
