# 27 - EURUSD and GBPUSD had no live quote on account 111344

Owner report 2026-12-15 07:38-07:39 (Jalali 24/09/1405): signals #177 (EURUSD long)
and #178 (GBPUSD long) on live account `111344` were denied:

    قیمت لحظه‌ای از بروکر نرسید

The owner asked why these major symbols do not trade on `111344` and whether they
are absent from the broker's list.

## What the refusal means

The code was not denying `unknown_symbol`. Both symbols resolved from the link-9
snapshot (575 broker symbols) and reached `Mt5Adapter.mark_price`; the bridge
`ping` answered with a null price, which is `no_market_price`. The live account
had previously shown the same answer for USDCAD/GBPNZD while streaming XAUUSD.

## Root causes

1. `bridge/worker.py::_symbol` read `mt5.symbol_info` before calling
   `mt5.symbol_select`. On a terminal where an unselected symbol has no info
   yet, the function returned `None` before selecting it, so `_tick` never
   subscribed the symbol and returned no price.
2. Selection was attempted once. A `symbol_select` call made while the terminal
   was still settling could be missed, and the worker waited out the full 15
   seconds without trying again.
3. A null ping carried no reason, so `no_market_price` could not distinguish a
   missing symbol, a disabled symbol, an unselected symbol and a subscribed
   symbol with no tick.

## Tasks

- [x] T2701 **Select before reading info.** `_symbol` calls `symbol_select`
  before `symbol_info`; if the symbol is not visible after selection it selects
  and re-reads once.
- [x] T2702 **Keep trying during the wait.** `_tick` re-selects the symbol every
  ten attempts during the 15-second window.
- [x] T2703 **Carry the reason.** A null ping returns `message` and `result`
  with the last symbol, reason (`symbol_missing`, `symbol_disabled`,
  `not_selected`, `no_quote`), visibility, trade mode and terminal connection;
  the adapter keeps the reason on `NoMarketPriceError`.
- [ ] T2704 **Live verification.** Deploy v1.4.12 and restart the bridge agent
  so link 9's worker is re-copied into the prefix. A direct ping on `EURUSD.` and
  `GBPUSD.` must either return a positive price, or the ping result must name the
  exact reason; a new signal must reach sizing/margin rather than
  `no_market_price` once the quote path is healthy.

## Acceptance

- A symbol outside Market Watch is selected before its info is required.
- A missing symbol, a disabled symbol, an unselected symbol and a selected symbol
  without a tick are distinguishable from the bridge result.
- When a quote exists, ping returns it; when none exists, the denial remains one
  `no_market_price` row, not a retry loop.
- Unit tests pin selection-before-info, the quote, and the diagnostic reasons.

## Evidence

Unit tests in `tests/unit/test_mt5_worker.py` and
`tests/unit/test_mt5_pending.py`.

Live follow-up 2026-12-15: v1.4.12 was deployed and the agent restarted. The
ping on `EURUSD.`/`GBPUSD.` returned `visible=true`, `trade_mode=4` and
`no_quote`; MetaTrader logs showed the terminal had not authorized since
2026-12-13, so the actual blocker was the dead terminal session fixed in task 28
(`28-terminal-connected.md`). T2704 stays open until the connected terminal
returns positive quotes on a new signal.
