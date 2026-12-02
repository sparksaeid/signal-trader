# Feature Specification: Signal Trader platform v1

**Feature**: `001-platform-v1`
**Created**: 2026-12-02
**Status**: In progress
**Input**: The owner asked for a multi-tenant clone of the single-owner Shahpasand Crypto
Signal Trader, supporting crypto (BingX) and forex brokers (Aron Groups / MetaTrader 5),
with subscriptions, a strong extensible architecture, Docker, Git and a v1 release.

## Context

The source system is a single-owner Telegram signal trader. It reads channels with one
Telethon user session, parses signals, sizes them with a pure risk engine, and executes
on BingX USDT-M perpetual futures with venue-held stops and a sequential take-profit
ladder. It has a Telegram bot, a React Mini App and a PostgreSQL database.

This feature turns that system into a multi-tenant service without changing its trading
discipline:

- Every user signs in through the Telegram Mini App and has their own channels, exchange
  accounts, risk profile, reports and notifications.
- Each user connects their own Telegram account. A session supervisor runs one listener
  per active user and stores the session string encrypted.
- Each user can connect BingX accounts and MetaTrader 5 accounts. MT5 is reached through
  an hosted Wine bridge installed on the user's terminal; no MT5 password is stored.
- An admin manages plans, subscriptions and users manually in v1.
- The UI keeps the Shahpasand visual language and the existing five-tab structure.

## User scenarios

### US-1: Subscribe and onboard (P1)

A new Telegram user opens the Mini App. The platform creates a user row with a trial
subscription and walks them through: connect Telegram, add a channel, add a venue,
review risk, arm trading. The user sees exactly what is missing before the first signal.

**Acceptance**: a fresh user can reach an armed, tradeable state without an operator;
every step writes server state; the readiness panel names any missing prerequisite.

### US-2: Connect a Telegram account and choose channels (P1)

The user enters their phone number, the login code and, if enabled, their 2FA password.
The platform stores the resulting session encrypted, starts a listener for that user,
lists the channels the account can see, and lets the user enable the ones to trade.

**Acceptance**: the session survives a restart; a revoked session is reported and can be
replaced; another user's channels are never listed or read; login codes never appear in
logs or database rows.

### US-3: Trade a signal on BingX (P1)

A signal arrives in an enabled channel. The parser extracts symbol, side, entries, stop
and targets. The planner sizes the position, the gates decide, and the executor places
the entry with its stop attached, then the ladder from the actual fill. The reconciler
agrees with BingX and the user sees the position, notifications and report.

**Acceptance**: the existing single-owner contract suite still passes for the tenant
path; a tenant's trades, P&L and notifications are invisible to every other tenant.

### US-4: Trade a signal on MetaTrader 5 (P1)

The user adds an MT5 account with login, password and server. The platform provisions a
Wine-hosted terminal and a bridge worker, which registers the account and reports its
symbols. A signal produces a market or pending order with SL and TP, and the worker
reports the ticket and fills.

**Acceptance**: a demo Aron Groups account opens and closes an order from a signal; an
ambiguous command is not duplicated; a bridge that goes offline is marked unhealthy and
new entries are denied while protection remains.

### US-5: Manage access (P1)

An admin lists users, grants or extends a plan, suspends access and records a manual
payment. A suspended user can read their history but cannot open new trades. Every
admin action is audited with the acting admin.

**Acceptance**: the API refuses admin routes to a normal user; a suspended subscription
blocks execution but not reconciliation or closing; the audit names the actor.

### US-6: Keep the existing experience (P2)

The five tabs, the visual tokens, Persian-first bilingual copy, RTL, light/dark and the
hold-to-confirm controls remain. The app adds subscription and admin surfaces without
turning into a developer console.

**Acceptance**: the existing frontend tests pass; new screens use the same primitives;
no hard-coded English string appears in a Persian screen.

## Functional requirements

- **FR-1** The API authenticates Telegram Mini App `initData` for any Telegram user,
  creates or updates a user row, and issues a short-lived JWT carrying user id and role.
- **FR-2** Every tenant-owned table, repository and cache is keyed by `owner_id`; a
  request cannot select another tenant.
- **FR-3** A user has at most one active Telegram session row; session strings are
  encrypted with the master key and are never returned by an API.
- **FR-4** A session supervisor starts, stops and restarts one listener per active,
  subscribed user; a listener only watches channels owned by that user.
- **FR-5** The parser, gates and planner are shared by every tenant and remain pure.
- **FR-6** The venue port supports BingX and MT5; an MT5 account is represented by a
  connector link with a hashed one-time token and a command/result protocol.
- **FR-7** An MT5 command carries an idempotency key; the bridge worker ignores a repeated command;
  the core marks a timed-out command unknown and reconciles it.
- **FR-8** Plans and subscriptions are explicit rows. An inactive subscription blocks new
  entries, while protective orders, reconciliation and manual close remain available.
- **FR-9** Admin routes require the `ADMIN` role; every admin mutation is audited.
- **FR-10** The notification outbox routes each message to the owning user's Telegram chat
  and to that user's WebSocket subscribers only.
- **FR-11** The UI exposes onboarding, subscription, venue connection, Telegram connection,
  admin user/plan/subscription management and the existing five tabs.
- **FR-12** The project ships with Docker, Compose, migrations, CI, tests and an operator
  runbook.

## Non-functional requirements

- **NFR-1 Isolation**: cross-tenant reads and writes are prevented by repository design
  and tested; a response never contains another tenant's label, P&L or channel.
- **NFR-2 Security**: secrets encrypted at rest; logs scrubbed; auth rate limited; the
  bridge secret is deployment-only and compared in constant time.
  tokens hashed; admin actions audited.
- **NFR-3 Reliability**: the reconciler runs before trading and every 30 seconds; a
  restart adopts the venue's actual position mode; a failed critical task engages the
  kill switch.
- **NFR-4 Performance**: a tenant with two accounts and five channels is served by one
  process; a hundred tenants must be startable within the configured tenant cap.
- **NFR-5 Portability**: `uv sync`, `docker compose up`, `npm ci` from a clean clone;
  no machine-local path in tracked files.
- **NFR-6 Maintainability**: domain and adapters have no FastAPI, SQLAlchemy or ccxt
  imports; a new venue is additive.

## Out of scope for v1

- Online payment gateways; v1 uses manual admin activation.
- A shared channel catalog owned by the platform.
- MetaAPI or another third-party cloud MT5 provider; the planned scale-out path is MetaAPI after v1.
- EA-on-the-user's-own-terminal as the primary path; it is not part of v1 and may return
  later as a bring-your-own-terminal option.
- Real-money trading acceptance. The release may be armed only after the owner completes
  the manual demo gates.
- More than one venue per broker family (for example MT4) and more than one crypto venue.
- Mobile-native apps; the Telegram Mini App is the client.

## Success criteria

1. A fresh clone runs the API, migrations, bot, Mini App and tests with documented commands.
2. Two test tenants can be created; neither can see the other's accounts, channels,
   trades or reports, proven by tests.
3. A simulated signal for each tenant reaches the correct adapter and is recorded under
   the correct owner.
4. A BingX demo account and an MT5 demo account each complete the documented acceptance
   script.
5. The v1 image starts, reports ready, and a restore of a database dump is documented
   and exercised.
