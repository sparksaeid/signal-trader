# 28 - A cached account on a dead MT5 terminal was reported connected

After v1.4.12 was deployed and the bridge agent restarted on 2026-12-15, a
direct ping on link 9 (`111344`) returned:

    EURUSD. -> visible true, trade_mode 4, terminal_connected true, no_quote
    GBPUSD. -> visible true, trade_mode 4, terminal_connected true, no_quote
    XAUUSD. -> 3729.9 (the same cached price seen the day before)

The host showed only the link-4 terminal with a broker socket. The link-9
MetaTrader log had no authorization after 2026-12-13 03:11; after the restart it
only recorded `MCP bind error` and MQL5.community failures. Link-6 had the same
shape.

## Root cause

1. `bridge/worker.py::_initialize` treated a terminal as ready when
   `account_info().login/server` matched, even if `terminal_info().connected`
   was false. MT5 keeps cached account info across a terminal restart without a
   network session, so the worker skipped the credential login, stayed attached
   to a dead terminal and reported `CONNECTED` from its heartbeat.
2. `_heartbeat` and `_ping_diagnostic` reported `terminal_connected` as
   `terminal_info() is not None`, which is always true while the process runs.
   The core therefore considered the account healthy and sent signals to a
   terminal that had no live quotes. A frozen XAUUSD price masked the outage;
   EURUSD/GBPUSD had no cached tick, so they denied `no_market_price`.

## Tasks

- [x] T2801 **Require a live connection.** `_initialize`'s `matches()` requires
  `terminal_info().connected` and matching account info; when false it shuts
  down the cached attach and calls `initialize` with the stored login/password/
  server.
- [x] T2802 **Report the real connection.** `_terminal_connected()` reads
  `terminal_info().connected`; heartbeat and ping diagnostics use it and a ping
  on a disconnected terminal returns `terminal_disconnected` immediately.
- [x] T2803 **Live verification.** Deploy v1.4.13 and restart the agent; check
  the link-9 MetaTrader log shows `authorized on AronMarkets-MT5`, the host has
  an outbound broker socket for link-9, and pings on `EURUSD.`, `GBPUSD.` and
  `XAUUSD.` return positive prices. Then run a new signal on `111344`.

## Acceptance

- A cached account on a disconnected terminal never counts as logged in.
- A disconnected terminal sets the link degraded and does not produce a quote.
- A connected terminal returns live quotes for EURUSD, GBPUSD and XAUUSD.
- Unit tests pin the reconnect path, the heartbeat/ping connection state and
  the symbol-selection diagnostics from task 27.

## Evidence

Live 2026-12-15: v1.4.13 deployed at `ab0ec50` (image
`sha256:aab34a75a5a70622f3665afdb611372dc45b32fc96249d79de81a09fb74e72fc`,
readiness 200, package 1.4.13) and the bridge agent restarted. Link-9's
MetaTrader log authorized on AronMarkets-MT5 at 04:55:36 UTC (previous
authorization 2026-12-13 03:11:45) and synchronized 575 symbols; link-6 also
reconnected. Direct pings on link 9 at 04:56:30 returned EURUSD. `1.07359`,
GBPUSD. `1.28408` and XAUUSD. `3700.61` (gold moved from the stale cached
`3729.9`). All three links report `connected`.
