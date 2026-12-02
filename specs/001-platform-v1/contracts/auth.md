# Contract - Authentication and sessions

**Feature**: `001-platform-v1`

## POST /api/v1/auth/telegram

Request: `{ "init_data": "<Telegram WebApp initData>" }`

Verification:

- HMAC-SHA256 per Telegram's documented algorithm, using the bot token.
- `auth_date` no older than 24 hours (configurable).
- The `signature` field added by Bot API 8.0 is excluded from the check string, as the
  source already implements.
- The Telegram user id is not compared to a configured owner.

Response `200`:

```json
{
  "token": "<jwt>",
  "expires_at": "2026-12-02T15:00:00Z",
  "user": {
    "id": 12,
    "telegram_user_id": 123456,
    "first_name": "...",
    "username": "...",
    "language": "fa",
    "timezone": "Asia/Tehran",
    "role": "USER",
    "status": "ACTIVE"
  },
  "entitlements": {
    "status": "TRIALING",
    "period_end": "2026-12-09T15:00:00Z",
    "max_accounts": 2,
    "max_channels": 5,
    "can_trade": true,
    "can_read": true
  }
}
```

Refusals: `401 invalid_init_data`, `403 user_suspended`, `429 rate_limited`.

## JWT

- HS256 with `JWT_SECRET`.
- Claims: `sub` (owner id), `tg` (Telegram id), `role`, `jti`, `iat`, `exp`.
- TTL 15 minutes; `/auth/refresh` slides a still-valid token.
- A token whose `tg` no longer matches the owner row is rejected.
- A suspended/deleted user is rejected on every request, not only at login.

## POST /api/v1/auth/refresh

Requires a valid bearer token; returns a new token and the current user/entitlements.
Does not extend a suspended user.

## GET /api/v1/auth/me

Returns the same user/entitlements shape. Used by the client on cold open.

## Roles

- `USER`: tenant routes.
- `ADMIN`: tenant routes plus `/api/v1/admin/*`.
- A role is read from the database on each request; a token claim is a hint, not the
  authority.

## Rate limits

- `/auth/telegram`: 10 attempts per minute per IP, and 30 per hour per Telegram id.
- `/telegram/login/start`: 3 per 10 minutes per user.
- `/telegram/login/verify`: 5 per 10 minutes per login id.
