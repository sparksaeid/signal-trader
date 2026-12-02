# Data model 01 - Identity, sessions and billing

**Feature**: `001-platform-v1`

## owner

| Column | Type | Notes |
|---|---|---|
| id | BIGINT PK | surrogate tenant id used by every FK |
| telegram_user_id | BIGINT UNIQUE NOT NULL | Telegram identity |
| username, first_name, photo_url | text | display only |
| language | enum | `FA`/`EN`, default `FA` |
| timezone | text | IANA zone |
| role | enum | `USER`/`ADMIN`, default `USER` |
| status | enum | `ACTIVE`/`SUSPENDED`/`DELETED`, default `ACTIVE` |
| is_active | bool | retained for compatibility; `status` is authoritative |
| trial_started_at, trial_ends_at | timestamptz | nullable |
| last_seen_at | timestamptz | updated on auth, at most once a minute |

Constraints: unique `telegram_user_id`; an admin cannot be the last admin after a
demotion (application check with a row lock).

## telegram_session

| Column | Type | Notes |
|---|---|---|
| id | BIGINT PK | |
| owner_id | BIGINT FK | unique per owner where status != REVOKED |
| phone | text | masked in responses |
| session_ct | bytea | AES-GCM ciphertext of the StringSession |
| key_version | int | AAD component |
| status | enum | `PENDING`, `CONNECTED`, `ERROR`, `REVOKED` |
| last_error | text | sanitized |
| connected_at, last_seen_at, revoked_at | timestamptz | |

A partial unique index `(owner_id) WHERE status IN ('CONNECTED','ERROR')` prevents two
live sessions for one user.

## subscription_plan

| Column | Type | Notes |
|---|---|---|
| id | BIGINT PK | |
| code | text UNIQUE | `trial`, `monthly`, `quarterly` |
| name_fa, name_en | text | |
| duration_days | int | > 0 |
| price_usd | numeric(12,2) | 0 for trial |
| max_accounts | int | |
| max_channels | int | |
| is_trial | bool | at most one active trial plan |
| is_active | bool | |

## subscription

| Column | Type | Notes |
|---|---|---|
| id | BIGINT PK | |
| owner_id | BIGINT FK | |
| plan_id | BIGINT FK | snapshot of the plan is not copied; plan edits are audited |
| status | enum | `TRIALING`, `ACTIVE`, `EXPIRED`, `SUSPENDED`, `CANCELED` |
| period_start, period_end | timestamptz | end exclusive |
| source | enum | `TRIAL`, `ADMIN`, `PAYMENT` |
| note | text | |
| created_by | BIGINT FK owner | admin id or null for system |
| canceled_at | timestamptz | |

Index `(owner_id, period_end DESC)`. A user may have historical rows; at most one row in
`TRIALING`/`ACTIVE`.

## payment

| Column | Type | Notes |
|---|---|---|
| id | BIGINT PK | |
| owner_id | BIGINT FK | |
| subscription_id | BIGINT FK nullable | |
| amount | numeric(12,2) | |
| currency | text | `USD` default |
| method | enum | `MANUAL`, `CRYPTO` |
| reference | text | external id or receipt note |
| received_at | timestamptz | |
| recorded_by | BIGINT FK owner | |
| note | text | |

## audit_log

The existing table gains `actor_owner_id` (nullable) and `ip` (nullable). It remains
owner-scoped; admin actions are written under the target owner plus a global admin audit
row is not required in v1, but the actor id is always present.
