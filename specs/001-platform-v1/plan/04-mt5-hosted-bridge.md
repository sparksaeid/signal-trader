# Plan 04 - Hosted MetaTrader 5 under Wine

**Feature**: `001-platform-v1`

## Why hosted

The user requires execution while the subscriber's computer is off. A connector
installed on the subscriber's terminal cannot meet that. Version 1 therefore runs
one MetaTrader 5 terminal per MT5 account under Wine on a dedicated Linux host.

MetaAPI was evaluated and deferred. It is the right scale-out path when account
count makes self-hosting expensive, but v1 avoids a third-party per-account fee,
a foreign payment dependency and an extra custody boundary. The adapter port
keeps the door open: MetaAPI becomes another implementation, not a rewrite.

## Topology

```
Core (Docker, Linux)
  mt5_link  (account, login, server, password ciphertext, mode=HOSTED)
  mt5_command (outbound instructions)
  bridge API  (BRIDGE_TOKEN; not a user token)

Wine host (Linux + Wine, dedicated host or sidecar)
  bridge-agent
    - polls /bridge/v1/accounts
    - provisions one Wine prefix per account
    - starts one worker per account
    - reports process and terminal health
  prefix-<account>/
    drive_c/Program Files/MetaTrader 5/terminal64.exe
    worker/  (Windows Python + MetaTrader5 package + worker.py)
```

There is **no EA**. The worker is a Python process running under the same Wine
prefix as the terminal, using the official `MetaTrader5` package. It polls the
core, executes with `order_send`, and reports tickets, fills and account state.

## Account onboarding

1. The user adds an MT5 account in the Mini App: label, login, password, server,
   environment and accepted risk.
2. The core encrypts the password with AES-GCM, bound to the link row, and creates
   `mt5_link` with `mode=HOSTED`, `status=PENDING`.
3. The bridge agent sees the pending link, calls
   `POST /bridge/v1/accounts/{id}/provision`, receives login/server/password
   once and writes them into the terminal configuration inside the prefix.
4. The agent starts the terminal and the worker. The worker initializes
   `MetaTrader5` with the credentials and posts a heartbeat.
5. The link becomes `CONNECTED`; the account becomes healthy.
6. On terminal crash the agent restarts the prefix with backoff. Three failures
   mark the link `DEGRADED` and notify the user.

The plaintext password exists only in the provisioning response, the bridge
process while it configures the terminal, and the MT5 client. It is never logged.

## Worker responsibilities

- Poll `/commands` for its link.
- Execute `OPEN`, `MODIFY`, `CLOSE`, `CANCEL`, `SYNC_ACCOUNT`, `SYNC_SYMBOLS`,
  `PING` with the `MetaTrader5` package.
- Deduplicate by command id using a local journal.
- Post results and a heartbeat with account, positions and prices.
- Exit non-zero on a lost terminal; the agent restarts it.

## MT5 semantics

- Market orders use `TRADE_ACTION_DEAL`; pending orders use `TRADE_ACTION_PENDING`
  with limit/stop chosen from the current price, SL/TP attached, and an expiry.
- v1 requires a hedging account. A netting account is refused at registration.
- One TP per position in v1. The trade plan's first target is attached to the
  entry; the rest are reported as unsupported in the trade warnings.
- The worker owns the terminal; it never asks the user to install anything.

## Resource model

- One Wine prefix per account: roughly 400-900 MB RAM and 1-2 GB disk.
- `MT5_MAX_HOSTED_ACCOUNTS` bounds the bridge host. Beyond it, new links stay
  `PENDING` and the UI says capacity is full.
- Run the bridge close to the broker's servers; measure Aron Groups latency
  during the manual demo gate.

## MetaAPI path (later)

A future `MetaApiAdapter` implements the same `ExchangeAdapter` port. The
`mt5_link.mode` column becomes `METAAPI`, the bridge is not involved, and the
account form asks for credentials that are passed to the provider. No trading
logic changes.

## Files

```
bridge/
  agent.py                 # polls, provisions prefixes, supervises workers
  worker.py                # runs inside Wine; MetaTrader5 API; command loop
  wine/
    Dockerfile             # Wine + MT5 installer + Python
    entrypoint.sh
  README.md
```
