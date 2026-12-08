# Plan 10 - Settings that match the venue

**Scope:** the gates sheet, channel picker, and the denial it produces on a
small broker account. No schema change; no new service.

## Decisions

1. **One profile, venue-aware presentation.** A profile can serve both a broker
   and a crypto channel, so the sheet changes units, ranges and visible rows
   from the routed account's venue. It does not fork the saved rules.
2. **Leverage is not a broker rule.** MT5 sets leverage on the account;
   `order_send` has no leverage field. The rows are hidden for an MT5 sheet and
   execution reads `mt5_link.account_snapshot.leverage`. Crypto keeps its
   per-symbol leverage, which the adapter applies before the entry.
3. **Essential vs Advanced.** Essential: risk mode, risk per trade, open
   positions, direction, stop-rejection behaviour. Advanced: the hard ceiling,
   leverage (crypto), per-symbol cap, position/notional caps, daily limits,
   entry mode/entries, expiry, margin behaviour. Advanced is one disclosure,
   not a second screen.
4. **The hard ceiling is conditional.** In percent mode it follows the risk per
   trade and is hidden. In fixed-quantity/margin modes it is the only cap on
   implied risk, so it appears in Advanced.
5. **A seed, not a clamp.** Changing risk mode replaces the number with a
   venue-sized starting value; carrying 5% into 5 lots is the defect this
   removes.
6. **Search is a filter, not a new endpoint.** The dialog list is already in
   memory; filtering by NFKC-normalised title/username is enough for 200 rows.
7. **A minimum-lot denial carries the gap.** The smallest order's risk and the
   trade budget are the two numbers that turn a dead end into a decision.

## Verification

`gates.test.ts`, `settings.test.tsx`, `test_extract.py`, `test_risk_sizing.py`,
`test_denials.py`, full `pytest`, Mini App typecheck/lint/build, frontend suite,
then the release qualification.
