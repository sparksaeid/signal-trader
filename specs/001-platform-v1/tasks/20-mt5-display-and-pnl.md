# 20 - A broker card reads the broker's name, and its P&L is the venue's

Owner reports 2026-12-14: a denied MT5 card read `XAU/USDT`, an exchange pair,
and the Aron Demo positions showed an open P&L of 0.00.

## Root cause

**The card.** A denied trade never reaches the venue, so it has no
`exchange_symbol`; the card fell back to the canonical pair (`XAU/USDT`). The
route is MT5, so it should read the broker's instrument (`XAUUSD`), and an oil
signal should read the broker's `WTIUSD`, not `USOIL/USDT`.

**The P&L.** `at_price` re-derived the open result as
`(last - entry) * contracts`. That is correct for BingX, where `contracts` are
base units, but MT5 reports **lots**: a `+3.15` EURUSD position on 0.05 lots
became `0.0000315`, which the card formatted as `0.00`. The venue's own
`unrealized_pnl` (MT5 `profit`, BingX `unrealizedPnl`) was already on the
snapshot and should not be recomputed on MT5.

## Tasks

- [x] T2001 **The card uses the broker's spelling.** A denied MT5 trade's
  `symbol_display` resolves through `broker_display` (`XAUUSD`, `WTIUSD`,
  `US30`) instead of the exchange pair.
- [x] T2002 **The sentence matches.** `unknown_symbol` uses the same broker
  spelling and says "the venue does not list X", not "perpetual", which was
  never true for a broker.
- [x] T2003 **MT5 P&L is the venue's.** `at_price(..., derive=False)` keeps the
  venue's `unrealized_pnl` and only updates the last-traded price. BingX keeps
  the last-price derivation that its cards were designed around.

## Acceptance

- A denied MT5 card reads `XAUUSD`/`WTIUSD`, never `XAU/USDT`.
- An Aron Demo position with `profit=+3.15` reads `3.15`, not `0.00`.
- The dashboard/positions screen shows live P&L for MT5 positions; the
  headline remains realized-only and the open figure is separate.
- `ruff`, `mypy`, full `pytest`, Mini App typecheck/tests/build pass.

## Evidence

Unit tests pin the broker display (`XAUUSD`, `WTIUSD`, `US30`) and the MT5
`at_price` path (`derive=False` keeps `3.15`). Live evidence after the v1.4.5
deployment: `/system/state` for Aron Demo returns the venue's `profit` values,
not the lot-derived fractions. Recorded in `verification.md`.

Deployed 2026-12-14: v1.4.5 at `d1c3abb` (image
`sha256:79dcb9e34bce47bc87ae9062f0a74cf2dcf3b945c8e5a0ddf52b8708f43a65f1`,
readiness 200, package 1.4.5). `/api/v1/signals` returns `XAUUSD` for
`XAU/USDT:USDT` and `WTIUSD` for `USOIL/USDT:USDT`. `/system/state` for account 4
returns EURUSD `+3.5`, AUDJPY `+2.35`, EURJPY `-1.05`, GBPJPY `-0.66` and EURAUD
`-6.32`.

Known limit: the mark cache and the client price store are keyed by symbol, so
two open positions in the **same symbol on one account** share the last
position's P&L. The profile can allow up to five per symbol; fixing that needs a
per-trade key across the server and the Mini App.
