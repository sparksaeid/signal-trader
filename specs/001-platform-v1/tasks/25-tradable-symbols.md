# 25 - A symbol this account cannot trade is not "no price"

After v1.4.9 the USDCAD signal still failed with "the bridge did not return a
price". A direct ping on link 9 returned XAUUSD `3729.9` but USDCAD `null`, and
the fresh snapshot had `tick_value=0` for USDCAD/GBPNZD/XAUUSD. The v1.4.9
select-all pass also put every symbol in Market Watch, which can starve the live
terminal's feed.

## Root causes

1. `symbols_snapshot` did not carry `trade_mode`, so a symbol the account is not
   allowed to trade (disabled / close-only) still resolved and went to a price
   request. The auth was never told it was not tradable.
2. `trade_tick_value` is computed by the terminal after a symbol gets its first
   quote; the snapshot was synced before that, so an active NZD-quoted symbol
   (GBPNZD) kept `tick_value=0` even after a price was available.
3. Selecting all 575 symbols at sync was heavier than the live terminal's feed
   needed and may itself have delayed quotes.

## Tasks

- [x] T2501 **Carry `trade_mode`.** Worker `_symbols` includes it;
  `_spec_from_ea` marks disabled/close-only symbols `is_active=False`;
  `_resolve_symbol` skips inactive specs, so the executor denies
  `unknown_symbol` instead of asking for a price.
- [x] T2502 **Ping carries the tick value.** The worker's `ping` result returns
  `trade_tick_value`; `Mt5Adapter._price` applies a positive value to the spec;
  the executor re-reads `spec` after `mark_price`, before sizing.
- [x] T2503 **Do not select all at sync.** Revert to the plain list; the worker
  selects a symbol on demand (`_tick`, 15s) and the ping gets the tick value.
- [ ] T2504 **Live verification.** Deploy/restart, clear snapshots, re-sync;
  inspect USDCAD/GBPNZD `trade_mode`; a new USDCAD/GBPNZD signal must either
  read a price and reach sizing/margin, or be refused `unknown_symbol` if the
  account cannot trade it. US30 remains `unknown_symbol` (no index).

## Acceptance

- An account-disabled symbol never produces "the bridge did not return a price".
- An active symbol's ping updates its tick value so sizing is not blocked by a
  stale zero.
- `ruff`, `mypy`, full `pytest`, Mini App typecheck/tests/build pass.

## Evidence

Unit tests pin inactive resolution and the disabled trade mode. Live evidence
after v1.4.10: snapshot trade modes and test signal outcomes.
