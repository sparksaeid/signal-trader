# 16 - The signal card shows the venue's symbol

Short, feature-scoped task for the owner's report on 2026-12-10: every signal
read with the internal `:USDT` suffix, as if all accounts were crypto exchanges.

- [x] T1601 **The API resolves a display symbol.** `SignalSummary.symbol_display`
  sits beside the canonical `symbol`. A card with a trade uses that trade's
  symbol; a card with none uses the channel's enabled routes. All-MT5 routes
  convert the canonical pair to the broker's spelling (`XAU/USDT:USDT` ->
  `XAUUSD`); a crypto or mixed route shows the pair without the settle suffix
  (`BTC/USDT`).
- [x] T1602 **The card prefers it.** `adaptSignal` reads `symbol_display` first,
  then the canonical symbol, then `symbol_raw`. The canonical `symbol` stays on
  the wire for filters.
- [x] T1603 **One route query per page.** `RoutingRepository.for_channels` fetches
  the page's routes in one query; the detail endpoint uses `for_channel`.

## Acceptance

- A broker signal reads `XAUUSD` / `EURUSD`, never `:USDT`.
- A crypto signal reads `BTC/USDT`.
- A no-trade card on an all-MT5 channel reads the broker symbol; a mixed route
  reads the pair.
- The canonical `symbol` field is unchanged for any caller that filters by it.
- `ruff`, `mypy`, full `pytest`, Mini App typecheck/tests/build pass.

## Evidence

Unit tests pin the two conversions; the API test asserts a crypto card reads
`BTC/USDT` while `symbol` stays canonical; the frontend test prefers
`symbol_display`.

Live on the VPS (2026-12-10): `GET /api/v1/signals?limit=8` returned
`symbol_display` `XAUUSD` or `EURUSD` for every recent broker card while
`symbol` stayed `XAU/USDT:USDT` / `EUR/USDT:USDT`; signal 1206's detail returned
`EURUSD`.
