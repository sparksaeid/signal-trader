# Hosted MetaTrader 5 bridge

This directory is the platform side of MT5 execution. It is **not** an EA and it
does not run on the subscriber's machine. The platform runs one Wine prefix per
account, one MT5 terminal and one Python worker. The worker uses the official
`MetaTrader5` package, polls the core's command queue and reports results.

```
core (Docker)  <-- HTTPS --  agent.py  -- wine --  terminal64.exe
                                   \-- wine --  python worker.py
```

## Host requirements

- Linux x86_64 with Wine 9+ and a prepared MT5 terminal in a prefix.
- Windows Python 3.11 inside the prefix with `MetaTrader5` installed.
- One prefix per account: roughly 400-900 MB RAM and 1-2 GB disk.
- Outbound HTTPS to the core. No inbound port is opened.
- A host close to the broker's servers; measure the demo account before sizing.

The terminal and Python paths are inputs, not assumptions:

```bash
export MT5_ROOT=/srv/signal-trader/mt5
export MT5_TERMINAL='drive_c/Program Files/MetaTrader 5/terminal64.exe'
export MT5_PYTHON='drive_c/Python311/python.exe'
# Optional: sync only these symbols; empty means every broker symbol,
# which can be thousands and slow over Wine.
export MT5_SYMBOLS=EURUSD,GBPUSD,USDJPY,USDCHF,AUDUSD,USDCAD,NZDUSD,XAUUSD
export MT5_WORKER_SOURCE=/opt/signal-trader/bridge/worker.py
export ST_CORE_URL=https://signals.example.com
export ST_BRIDGE_TOKEN='...'
python3 bridge/agent.py
```

## One-time prefix preparation

For each account, or once as a template copied per account:

1. `WINEPREFIX=/srv/signal-trader/mt5/template wineboot -i`
2. Install the broker's MT5 terminal into the prefix.
3. Install Windows Python 3.11 in the prefix and run
   `python -m pip install MetaTrader5`.
4. Copy the template to `link-<id>` when the agent first provisions the account.
5. Verify the terminal opens and the worker can call `mt5.initialize`.

The agent writes `worker-config.json` with login, server and password, starts the
terminal and the worker, then the worker deletes the config immediately after
`mt5.initialize`. The password is never written to a log.

## Capacity

`MT5_MAX_HOSTED_ACCOUNTS` (default 20) bounds the agent. A second host runs a
second agent with the same `BRIDGE_TOKEN`; the core spreads links by `wine_prefix`
and can be extended with a host id later.

## Failure policy

- Terminal or worker exits: the agent restarts with exponential backoff
  (5s to 120s).
- Three consecutive failures: the link is `DEGRADED`; the core denies new entries
  but the broker keeps the existing SL/TP.
- A revoked link: the agent terminates both processes and keeps the prefix for
  seven days for diagnosis, then removes it out of band.

## Security

- `BRIDGE_TOKEN` is a deployment secret; never put it in a browser or a log.
- The MT5 password is decrypted by the core only for `provision`, and is stored
  in a private config file for the few seconds before `mt5.initialize`.
- Run the agent as an unprivileged user; the Wine prefix is the only writable
  state it needs.

## Tests

`worker.py` is Windows-only and is not imported by the Linux test suite. The core
test suite uses a fake bridge transport against the same command/result contract;
the manual demo gate exercises the real Wine worker.
