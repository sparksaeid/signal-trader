# Research and decisions

**Feature**: `001-platform-v1`

## Source-system findings

The source is a single-owner system with a strong trading core. It already carries
`owner_id` on tenant tables and a repository base that forces owner filtering, which is
the right foundation. The main single-owner assumptions are:

1. `Settings.owner_telegram_id` gates authentication and is compared on every token.
2. `UnitOfWorkFactory` is constructed with one owner id and shared by API and workers.
3. The Telethon listener uses one session string from settings and refreshes one global
   channel set.
4. `TelegramTransport` sends every notification to one chat id.
5. The WebSocket `Hub` has one history and broadcasts to every subscriber.
6. `AdapterPool` starts every account in the database at boot.
7. The bot's security check allows one Telegram user.

Each is replaced by an explicit tenant dimension. The trading core (planner, gates,
executor, bracket, trailing, reconciler, closer) is reused with a per-tenant composition
root.

## Key design choices

### R-1 Tenant runtime instead of a global owner

Each active tenant gets a `TenantRuntime` built with a `UnitOfWorkFactory` bound to that
tenant's id. It owns that tenant's adapter pool, listener, executor, reconciler, watchdog
and notification dispatcher. The platform process supervises these runtimes and hosts
the API, bot and admin services.

Rejected: passing `owner_id` into every trading call. It would touch every function, make
the pure domain impure and leave no structural place to enforce isolation.

Rejected: a process per tenant. It gives isolation but multiplies memory and deployment
complexity before there is evidence it is needed. The runtime boundary is kept so it can
become a process boundary later.

### R-2 Per-user Telethon sessions

A session string is a credential equivalent to a logged-in Telegram account. It is stored
as AES-256-GCM ciphertext with the owner id and session row id as AAD. A supervisor reads
active sessions, decrypts in memory, starts listeners and stops them when the
subscription or the user disables the session. Login is a short-lived in-memory flow.

Rejected: a shared platform userbot. It cannot read a follower's private paid channels,
and it centralizes a single point of compromise.

Rejected: bot-as-admin. It only works for channels the user owns.

### R-3 MetaTrader 5 through a hosted Wine bridge

MT5 has no official retail REST API. The v1 bridge runs one terminal and one worker per
account under Wine. The worker uses the official `MetaTrader5` package, polls the core's
command queue, executes locally and reports tickets, fills and account state. The core
uses the same `ExchangeAdapter` port as BingX.

Rejected for v1: a user-installed EA (requires the user's machine to be on), and
cloud-hosted terminals with stored passwords at a third-party provider (MetaAPI), which
adds per-account cost and an extra custody boundary. MetaAPI remains the planned v1.1
scale-out path.

### R-4 MT5 signal shape

MT5 holds one take-profit per position. V1 opens a market or pending order with one SL
and the first TP. The core marks the remaining targets in the trade plan as unsupported
for that account and warns the user. A future feature can split the position into one
hedged ticket per target.

### R-5 Subscription enforcement

The subscription is a database row, not a column on the user. It records plan, period,
status and source. A small `Entitlements` object is computed per request and passed to
the API and trading gate. Expiry is evaluated from `period_end` and the current time; a
background task flips stale rows to `EXPIRED` and emits an audit row.

### R-6 WebSocket isolation

`Hub` keeps a ring buffer per owner. `publish(owner_id, ...)` writes only to that buffer
and that owner's subscribers. `subscribe(owner_id)` replays only that owner's events.
The socket handshake carries the JWT; the server never trusts a query-string owner id.

### R-7 Notification routing

The outbox row already belongs to an owner. The dispatcher resolves the owner's Telegram
chat id and the owner's language, renders, and sends through one bot with per-chat rate
limiting. A missing or blocked chat is a permanent delivery failure and is recorded.

### R-8 Admin role

The role lives on the user row. `ADMIN_TELEGRAM_IDS` is a bootstrap allow-list; on login,
a matching user is promoted and the promotion is audited. Removing every admin is
prevented by a check that refuses the last-admin demotion.

## Open technical questions

- Aron Groups API availability: if a documented REST API appears, it can become a second
  MT5 adapter behind the same port.
- MT5 netting accounts: v1 requires hedging accounts; netting support needs a different
  reconciliation key.
- LLM cost allocation per tenant: v1 keeps the existing daily budget per tenant so one
  user cannot exhaust another's quota.
