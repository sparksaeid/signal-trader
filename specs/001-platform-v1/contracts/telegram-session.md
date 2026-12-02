# Contract - Telegram login and channel discovery

**Feature**: `001-platform-v1`

## POST /api/v1/telegram/login/start

Request: `{ "phone": "+98912..." }`

Response: `{ "login_id": "<opaque>", "expires_at": "..." }`

The server creates a Telethon client in memory and calls `send_code_request`. The phone
number is normalized to E.164. The response never says whether the number exists on
Telegram; provider errors are mapped to a generic message plus a correlation id.

## POST /api/v1/telegram/login/verify

Request: `{ "login_id": "...", "code": "12345", "password": "optional-2fa" }`

On success:

- The session string is encrypted and stored in `telegram_session`.
- Previous live sessions for the user are revoked.
- The session supervisor is woken to start a listener.
- Response: `{ "status": "CONNECTED", "phone": "+9891...", "connected_at": "..." }`.

On a 2FA challenge: `{ "status": "PASSWORD_REQUIRED" }` and the login remains pending
for the same five-minute window.

Failures: `400 invalid_code`, `400 invalid_password`, `410 login_expired`,
`429 too_many_attempts`. The code and password are never logged.

## GET /api/v1/telegram/session

Returns `{status, phone_masked, connected_at, last_seen_at, last_error}`. `session_ct` is
never returned.

## DELETE /api/v1/telegram/session

Revokes the current session, stops the listener, keeps historical messages and channels.
Response `204`.

## GET /api/v1/telegram/channels

Uses the user's connected client to list dialogs. Each item:

```json
{"tg_chat_id": -100123, "title": "...", "username": "...", "kind": "channel",
 "is_private": true, "enabled": false, "already_added": false}
```

Paginated with `limit`/`offset`; the server caps at 200 per call.

## POST /api/v1/channels

Accepts `{ "tg_chat_id": -100123 }` or `{ "username": "@..." }` plus optional title,
mode, parser hints and routing. The server resolves the entity through the user's client,
stores `access_hash`, and creates the owner-scoped row. A duplicate returns `409`.

## Session states

`PENDING`, `CONNECTED`, `ERROR`, `REVOKED`.

- `CONNECTED` listeners are supervised.
- `ERROR` is set after three consecutive connection failures; the user must reconnect.
- `REVOKED` is terminal; the ciphertext may be overwritten or deleted after 30 days.
