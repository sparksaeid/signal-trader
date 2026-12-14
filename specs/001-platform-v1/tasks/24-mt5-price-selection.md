# 24 - US30, USDCAD and GBPNZD signals said "the bridge did not return a price"

Owner report 2026-12-14: Signal Trader Test signals 2621 (US30), 2622 (USDCAD)
and 2623 (GBPNZD) all failed with:

    could not read the venue: the bridge did not return a price

## Root causes

**US30.** The live Aron account lists `US30YTBond.` (the 30-year Treasury bond)
but no US30 index. The resolver's prefix pass matched the bare candidate `US30`
against `US30YTBond`, so the platform asked the bond for a quote, got nothing,
and reported "no price". A bare index must be exact-only; a prefix is for a
broker suffix on a quote-paired symbol (`EURUSD` -> `EURUSDm`).

**USDCAD / GBPNZD.** Both exist as `USDCAD.` and `GBPNZD.`, but neither was in
the terminal's Market Watch and both had `tick_value = 0`. `_tick` only called
`symbol_select` when the symbol was reported invisible, and waited only 5
seconds for the first quote; the live feed did not deliver a tick in that
window. The bridge returned no price.

## Tasks

- [x] T2401 **Bare bases are exact-only.** `_resolve_symbol` prefix matching
  starts at quote-paired candidates (length >= 6); `US30` no longer becomes
  `US30YTBond`.
- [x] T2402 **Select and wait.** `_symbol` calls `symbol_select` unconditionally;
  `_tick` waits 15 seconds (30 × 0.5) for a positive quote.
- [x] T2403 **Refresh every spec.** `_symbols` selects every broker symbol and
  re-reads `symbol_info`, so the snapshot's `tick_value` is populated for
  non-USD quotes such as GBPNZD. Existing links must be re-synced.
- [ ] T2404 **Live verification after deploy.** Restart the agent, clear the
  symbol snapshots, restart the app, and check the fresh snapshot has non-zero
  tick values for USDCAD/GBPNZD and no US30. A new USDCAD/GBPNZD test signal
  should read a price and reach sizing/margin; US30 should be `unknown_symbol`.

## Acceptance

- `US30` on the live account is refused `unknown_symbol`, not "no price".
- A newly selected live symbol gets a positive tick within 15 seconds.
- USDCAD/GBPNZD signals read a price; the next refusal, if any, is margin/risk.
- `ruff`, `mypy`, full `pytest`, Mini App typecheck/tests/build pass.

## Evidence

Unit test pins `US30` not matching `US30YTBond`. Live evidence after the v1.4.9
deploy: fresh snapshot tick values and the test signals' outcomes.
