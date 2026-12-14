# 26 - A symbol with no live quote is a denial, not an exchange outage

Owner report 2026-12-14: Signal Trader Test signals 2621 (US30), 2622 (USDCAD)
and 2623 (GBPNZD) kept producing:

    could not read the venue: the bridge did not return a price

## What the live account actually returns

After v1.4.10 the link-9 snapshot has 575 symbols, `USDCAD.`, `GBPNZD.` and
`XAUUSD.` all with `trade_mode=4` (full). A direct bridge `ping` on link 9:

- `XAUUSD.` -> `3729.9`
- `USDCAD.` -> `null` (the worker selected it and waited 15 seconds)

The live account streams gold but has no quote for USDCAD/GBPNZD; US30 is not
listed at all (only `US30YTBond.`, which is disabled). The platform was treating
the empty ping as a bridge outage (`ExchangeUnavailableError`), so the execution
worker retried the signal every few seconds with "the exchange did not respond".

## Tasks

- [x] T2601 **Separate the answer from the outage.** `Mt5Adapter._price` raises
  `NoMarketPriceError` when the bridge replies with no/zero price, while a
  command failure remains `ExchangeUnavailableError`.
- [x] T2602 **Deny once with the real words.** The executor catches
  `NoMarketPriceError` and creates a denied trade with `no_market_price`,
  reusing the broker-no-live-price explainer. The retry loop stops because the
  signal now has a trade row.
- [x] T2603 **Live verification.** Deploy v1.4.11 and run a new USDCAD/GBPNZD
  test signal: it must be one denied row with `no_market_price`, not repeated
  "could not read the venue". US30 remains `unknown_symbol`.

## Acceptance

- No quote = `no_market_price`, one denied trade, no retry loop.
- Bridge/terminal failure still = unavailable/skipped.
- Gold on 111344 still reaches the real size/margin refusal; the account holds
  10.66 USD and cannot place 0.01 XAUUSD.

## Evidence

Live after v1.4.10: XAUUSD ping 3729.9, USDCAD ping null, trade_mode 4 for
USDCAD/GBPNZD/XAUUSD. A new test signal after v1.4.11 records the corrected
denial.

Deployed 2026-12-14: v1.4.11 at `0485d94` (image
`sha256:c7b7fa01286f89af0fefe94f65739ec5c5a63e039f47e67f38584ba06c25df2d`,
readiness 200, package 1.4.11). Test signal 2628 (USDCAD short) produced trade
165: denied `no_market_price` with `{"symbol": "USDCAD"}` -- one row, no retry.
