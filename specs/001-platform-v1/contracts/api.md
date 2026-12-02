# Contract - HTTP API and WebSocket

**Feature**: `001-platform-v1`

Base: `/api/v1`. JSON only, UTF-8, `Cache-Control: no-store` on auth responses.

## Public

| Method | Path | Auth |
|---|---|---|
| GET | `/health` | none |
| GET | `/health/ready` | none |
| GET | `/meta/enums` | none |
| POST | `/auth/telegram` | none |

## Tenant

| Method | Path | Notes |
|---|---|---|
| POST | `/auth/refresh`, GET `/auth/me` | |
| GET | `/dashboard` | |
| GET | `/signals`, `/signals/{id}` | |
| GET | `/trades`, `/trades/{id}` | |
| POST | `/trades/{id}/close` | |
| PATCH | `/trades/{id}/stop` | |
| GET | `/reports/...` | |
| GET/POST/PATCH | `/accounts`, `/accounts/{id}` | |
| POST | `/accounts/{id}/ea-token` | MT5 only |
| GET/POST/PATCH | `/channels`, `/channels/{id}` | |
| GET/PATCH | `/risk-profiles/{id}` | |
| GET/PATCH | `/defaults` | |
| GET/PUT | `/routing/...` | |
| GET | `/system/status`, `/system/audit` | |
| GET/POST | `/telegram/...` | |
| GET | `/subscriptions/plans`, `/subscriptions/me` | |
| WS | `/ws` | JWT in first frame |

## Admin

| Method | Path |
|---|---|
| GET | `/admin/users` |
| PATCH | `/admin/users/{id}` |
| GET/POST/PATCH | `/admin/plans` |
| GET/POST | `/admin/subscriptions` |
| GET/POST | `/admin/payments` |
| GET | `/admin/audit` |
| GET | `/admin/health` |

## Bridge

The bridge host authenticates with `BRIDGE_TOKEN`; there is no per-user token.

| Method | Path | Purpose |
|---|---|---|
| GET | `/bridge/v1/accounts` | hosted links and terminal state |
| POST | `/bridge/v1/accounts/{id}/provision` | credentials + prefix setup |
| POST | `/bridge/v1/accounts/{id}/status` | terminal health |
| GET | `/bridge/v1/commands?link_id=` | long poll |
| POST | `/bridge/v1/results` | command result |
| POST | `/bridge/v1/heartbeat` | account and position snapshot |

## WebSocket

- The client opens `/api/v1/ws`, sends `{token, since_seq}` within 5 seconds.
- The server verifies the JWT, binds the connection to that owner and replays
  `since_seq` from that owner's buffer only.
- Event frames: `{seq, type, at, data}`.
- The server sends `{type:"gap"}` when the requested sequence is older than the buffer.
- A connection is closed on an expired token, a suspended user, or 30 seconds without a
  ping.
- The bridge worker never uses the WebSocket.

## Errors

```json
{"error": {"code": "subscription_inactive", "message": {"fa": "...", "en": "..."},
 "reason": "...", "correlation_id": "..."}}
```

The correlation id is safe to show; it never contains a secret. 401/403/404 semantics are
stable and documented in `src/api/errors.py`.
