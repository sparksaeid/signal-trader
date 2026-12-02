# Contract - Hosted MT5 bridge protocol

**Feature**: `001-platform-v1`

Base: `https://<host>/api/v1/bridge/v1`
Auth: `Authorization: Bearer <BRIDGE_TOKEN>` on every call.
Content type: `application/json; charset=utf-8`.
All timestamps are ISO-8601 UTC. Prices and volumes are decimal strings.

The bridge is a trusted platform service. It runs one worker per hosted MT5
account, each in its own Wine prefix. There is no per-user token and no EA.

## GET /accounts

Returns every hosted link with `link_id`, `account_id`, label, environment,
login, server, status, `wine_prefix` and last heartbeat. The bridge uses it to
decide which workers should exist.

## POST /accounts/{link_id}/provision

Returns the credentials once:

```json
{
  "link_id": 7,
  "account_id": 12,
  "label": "Aron live",
  "environment": "live",
  "login": 12345678,
  "server": "AronGroups-Live",
  "password": "..."
}
```

The response is `Cache-Control: no-store`. The link moves to `PROVISIONING`. A
second call returns the same credentials; the bridge may retry after a crash.

## POST /accounts/{link_id}/status

```json
{"status": "CONNECTED", "wine_prefix": "/srv/mt5/7", "error": null}
```

Allowed statuses: `PROVISIONING`, `CONNECTED`, `DEGRADED`, `REVOKED`.

## GET /commands?link_id=7&wait=25

Long poll. The server holds the request up to `wait` seconds (max 30) when no
command is pending. Response:

```json
{
  "commands": [
    {
      "id": "3f2c...",
      "seq": 41,
      "kind": "OPEN",
      "expires_at": "2026-12-02T15:01:00Z",
      "payload": {
        "symbol": "EURUSD",
        "side": "BUY",
        "volume": "0.12",
        "order_type": "MARKET",
        "price": null,
        "sl": "1.08250",
        "tp": "1.09100",
        "deviation": 20,
        "magic": 730001,
        "comment": "st-1234-entry-1",
        "client_order_id": "st-1234-entry-1"
      }
    }
  ],
  "server_time": "2026-12-02T15:00:00Z"
}
```

The command is atomically marked `SENT`. A repeat poll may return the same
command only while it is still `SENT` and unexpired; the worker must deduplicate
by `id`.

## POST /results

```json
{
  "id": "3f2c...",
  "status": "OK",
  "retcode": 10009,
  "ticket": 987654321,
  "order": 987654320,
  "filled_volume": "0.12",
  "price": "1.08412",
  "sl": "1.08250",
  "tp": "1.09100",
  "message": "done"
}
```

`status`: `OK` | `REJECTED` | `ERROR`. A rejected command records the retcode
and message and is not retried by the worker. A lost result leaves the command
`UNKNOWN`; the reconciler settles it from positions and deals.

## POST /heartbeat

```json
{
  "link_id": 7,
  "terminal_connected": true,
  "account": {
    "balance": "10000.00", "equity": "10020.50", "margin_free": "9000.00",
    "margin_used": "1000.00", "leverage": 100, "currency": "USD"
  },
  "positions": [
    {"ticket": 987654321, "symbol": "EURUSD", "type": "BUY", "volume": "0.12",
     "price_open": "1.08412", "price_current": "1.08430",
     "sl": "1.08250", "tp": "1.09100", "profit": "2.40",
     "magic": 730001, "comment": "st-1234-entry-1"}
  ]
}
```

The heartbeat updates the link, the account health and the position snapshot.
The bridge sends one every 30 seconds and immediately after a fill.

## Idempotency and ordering

- `seq` is monotonic per link. The worker rejects a command whose `seq` is not
  greater than the last executed sequence for that link, except for an exact
  repeat of a command id.
- The worker stores `(id, seq, result)` in a local journal for 24 hours and
  re-posts the stored result on a duplicate.
- A command whose `expires_at` has passed is not executed; the worker posts
  `REJECTED` with `expired`.

## Security

- `BRIDGE_TOKEN` is a deployment secret, compared in constant time, never sent
  to a browser.
- The MT5 password is decrypted only inside `provision` and is never logged.
- The worker must use HTTPS; plain HTTP is refused in production.
- The worker never sends the MT5 investor password or any platform secret back.
