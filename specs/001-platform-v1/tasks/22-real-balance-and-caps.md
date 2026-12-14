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
- [ ] T2203 **Place a real pending gold order on 111344.** Pending deployment and
  a margin check. The account holds 10.66 USD; Aron's demo XAUUSD contract is
  100 oz, so 0.01 lot at 1:100 needs roughly 37 USD of margin and the planner
  denies before the venue. If the live symbol matches, the account must be
  funded, leverage raised, or a smaller instrument tested instead.

## Acceptance

- A funded MT5 account with zero reported equity no longer denies `no_balance`.
- The daily loss cap is visible without opening Advanced on a channel sheet.
- A gold pending order on `111344` either rests at the broker or the exact
  margin/balance refusal is recorded; no simulated order is called a success.
- `ruff`, `mypy`, full `pytest`, Mini App typecheck/tests/build pass.

## Evidence

Unit tests pin the balance fallback (zero equity with no positions becomes the
balance; a position keeps the zero). The live order attempt is recorded after
the v1.4.7 deployment with the account balance and the planner's answer.
