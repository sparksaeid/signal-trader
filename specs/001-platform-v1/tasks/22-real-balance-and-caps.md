# 22 - A funded MT5 balance is usable, the caps are visible, and a real test order

Owner report 2026-12-14:

1. The daily loss cap is still not visible in the gates.
2. Channels routed to the real account `111344` are denied with an account
   balance of zero.
3. Place a real pending gold order on `111344` to prove the route.

## Root cause

**The zero balance.** Trades 146 and 147 on `111344` were denied
`no_balance` with `{"equity": "0.0"}`. `mt5_link.account_snapshot` held
`balance=10.66`, `equity=0`, `margin_free=0` and no positions. MT5 can report
zero equity/free for a funded account before its account state is populated;
`fetch_balance` passed that zero straight to the risk engine.

**The cap.** `dailyLoss` is a real `group: 'advanced'` gate and is not in the
broker's hidden set, but the Advanced disclosure is collapsed by default, so it
was easy to miss -- especially when the channel sheet opens straight onto the
rules.

## Tasks

- [x] T2201 **Use the balance when equity is a glitch.** `_balance_from_snapshot`
  uses `balance` for equity and free margin when there are no positions and the
  terminal reports zero. With positions open, the venue's zero is kept.
- [x] T2202 **Open the channel's Advanced gates.** The gates sheet opens the
  Advanced section by default when it is editing a channel's rules, so the
  daily loss cap and notional cap are visible.
- [ ] T2203 **Place a real pending gold order on 111344.** Attempted on 2026-12-14
  with test signal 2485 (XAUUSD buy limit 3600, SL 3595, TP 3615): the executor
  reached trade 152 and denied `invalid_stop` (distance `5`) because a 5 USD stop
  is inside the 20 bps cost buffer. The account also holds only 10.66 USD, and
  0.01 XAUUSD at the live 100 oz contract and 1:100 needs roughly 37 USD of
  margin. No order was placed; no simulated order is called success. Funding the
  account or raising leverage is required for gold.

## Acceptance

- A funded MT5 account with zero reported equity no longer denies `no_balance`
  (test signal 2485 reached `invalid_stop`, past the balance gate).
- The daily loss cap is visible without opening Advanced on a channel sheet.
- A gold pending order on `111344` is either placed or its exact refusal is
  recorded; it is not reported as placed when it was not.
- `ruff`, `mypy`, full `pytest`, Mini App typecheck/tests/build pass.

## Evidence

Unit tests pin the balance fallback (zero equity with no positions becomes the
balance; a position keeps the zero). v1.4.7 is deployed at `7d74a56` (image
`sha256:9839707d2453b0e4895dd1377c8f6e81340efd4ba7a521a1d8fb3ab3b822bbaa`,
readiness 200, package 1.4.7). The real test signal 2485 produced trade 152:
`XAUUSD` long, status `denied`, `invalid_stop`, distance `5` -- the balance gate
was passed. The gold pending order was **not** placed: a 5 USD stop is inside
the cost buffer, and 0.01 XAUUSD at 100 oz / 1:100 needs about 37 USD margin
against 10.66 USD.
