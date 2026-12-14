# 23 - A valid stop is not "on the wrong side"

Owner report 2026-12-14: the signal

    XAUUSD - BUY NOW خرید
    Entry: 3694   Limit: 3689
    TP1 3697  TP2 3700  TP3 3703
    Stoploss: 3684

was refused with "the stop is on the wrong side", but 3684 is below the 3694
entry. The stop is not wrong.

## Root cause

The live MT5 `XAUUSD.` spec in `mt5_link.symbols_snapshot` carried
`tick_value = 0.0`. `_risk_per_unit` returned zero, and
`_budget_and_quantity` turned that into `DenyCode.INVALID_STOP` with
`{"distance": "45.9"}` (trade 153). The distance is the market-entry-to-stop
distance; the zero was the tick value, not the side.

The signal was a **market** buy (entry_type `market`) and the market was above
the written entry, so the planner measured 45.9 from the market to 3684. That is
a valid long stop; the sizing could not value a lot because the tick value was
zero.

## Tasks

- [x] T2301 **Fallback for a USD-quoted zero tick value.** `_spec_from_ea` uses
  `contract_size * tick_size` when the venue reports zero/None and the quote is
  USD (Aron XAUUSD: 100 × 0.01 = 1.0).
- [x] T2302 **Name the real refusal.** A zero per-unit value raises
  `tick_value_missing`, with a sentence about Market Watch and re-sync, instead
  of `invalid_stop`.
- [ ] T2303 **Trade the owner's signal.** Still blocked by the account size: the
  signal's market stop distance is 45.9 USD; 0.01 XAUUSD (1 oz) risks 45.9 USD,
  above profile 6's 5 USD budget, and the 100 oz / 1:100 margin is about 37 USD
  against 10.66 USD. The platform must refuse; the refusal should read
  `below_min_notional` / `insufficient_margin`, not a wrong-side stop.

## Acceptance

- The owner's 3684 stop is accepted as a long stop; the refusal, if any, names
  the size/margin/spec problem.
- A zero tick value never renders as "stop on the wrong side".
- No trade is placed on 111344 for this signal at its current balance.

## Evidence

Unit tests pin the USD tick-value fallback and the `tick_value_missing` refusal.
Trade 153 is the live evidence of the old mislabel. A new test signal with the
same shape is executed after the v1.4.8 deploy to record the corrected refusal.

Deployed 2026-12-14: v1.4.8 at `745478b` (image
`sha256:7796471c801e3464c6578f2fd40cb4cdb7bad7e92a00cdf5553b2dc1f703c5db`,
readiness 200, package 1.4.8). Test signal 2505 (same XAUUSD BUY NOW, stop 3684)
produced trade 154: `denied` / `risk_exceeded`, loss `46.31` USD, risk
`434.43%` of the 10.66 account against the 100% cap. The stop was accepted; the
refusal is the real size/risk problem, not a wrong-side stop.
