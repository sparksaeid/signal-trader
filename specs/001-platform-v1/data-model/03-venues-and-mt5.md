# Data model 03 - Venues and hosted MT5

**Feature**: `001-platform-v1`

## mt5_link

One row per hosted MT5 account connector.

| Column | Type | Notes |
|---|---|---|
| id | BIGINT PK | |
| owner_id | BIGINT FK | tenant |
| exchange_account_id | BIGINT FK UNIQUE | the account this link executes for |
| mode | enum | `HOSTED` in v1; `METAAPI` future |
| password_ct | bytea | encrypted MT5 password |
| key_version | int | AAD component |
| status | enum | `PENDING`, `PROVISIONING`, `CONNECTED`, `DEGRADED`, `REVOKED` |
| terminal_build | int | worker reports |
| broker_company | text | |
| login | BIGINT | MT5 account number |
| server | text | |
| currency | text | account currency |
| hedging | bool | false is refused in v1 |
| symbols_snapshot | jsonb | last reported specs |
| account_snapshot | jsonb | balance and last positions |
| wine_prefix | text | bridge-local path; never exposed to the user |
| last_seen_at | timestamptz | heartbeat |
| last_error | text | sanitized |
| created_at, revoked_at | timestamptz | |

There is **no token column**. The bridge authenticates with the deployment-wide
`BRIDGE_TOKEN`; a per-link credential would be a second secret to distribute and
revoke for no benefit.

## mt5_command

| Column | Type | Notes |
|---|---|---|
| id | BIGINT PK | |
| owner_id | BIGINT FK | |
| link_id | BIGINT FK | |
| command_uid | uuid UNIQUE | idempotency key sent to the worker |
| seq | BIGINT | monotonic per link |
| kind | enum | `OPEN`, `MODIFY`, `CLOSE`, `CANCEL`, `SYNC_ACCOUNT`, `SYNC_SYMBOLS`, `PING` |
| payload | jsonb | validated against the bridge contract |
| status | enum | `PENDING`, `SENT`, `OK`, `REJECTED`, `ERROR`, `UNKNOWN`, `EXPIRED` |
| attempts | int | polls delivered |
| created_at, sent_at, completed_at, expires_at | timestamptz | |
| result | jsonb | retcode, ticket, price, volume, message |
| trade_id, order_id | BIGINT nullable | links back to the trading rows |

Unique `(link_id, seq)`. Index `(link_id, status, created_at)` for the poll.

## mt5_event

| Column | Type | Notes |
|---|---|---|
| id | BIGINT PK | |
| owner_id | BIGINT FK | |
| link_id | BIGINT FK | |
| kind | enum | `HEARTBEAT`, `POSITION`, `DEAL`, `ACCOUNT`, `SYMBOL`, `ERROR` |
| payload | jsonb | bounded, validated |
| received_at | timestamptz | |
| processed_at | timestamptz | nullable |

Index `(link_id, kind, received_at)`. Events are retained 30 days.

## Lifecycle

```
PENDING --bridge claim--> PROVISIONING --worker heartbeat--> CONNECTED
CONNECTED --stale--> DEGRADED --heartbeat--> CONNECTED
CONNECTED --revoke--> REVOKED
```

A `DEGRADED` link denies new entries; existing positions keep their broker-held
SL/TP. A revoked link cannot be reactivated; the user creates a new account.

## Command lifecycle

```
PENDING --poll--> SENT --result OK--> OK
SENT --result REJECTED--> REJECTED
SENT --timeout--> UNKNOWN --reconcile--> OK/ERROR
PENDING --expires_at passed--> EXPIRED
```

`UNKNOWN` is never resent. The reconciler asks the bridge worker for open
positions and deals by magic/comment and resolves the row from evidence.
