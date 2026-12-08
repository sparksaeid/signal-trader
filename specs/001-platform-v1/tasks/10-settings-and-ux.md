# 10 - Settings simplification and venue correctness

Short, feature-scoped tasks for the settings/UX batch. Each task is one coherent
change with a test; no task is a rewrite.

- [x] T1001 **Venue-aware risk values.** A fixed quantity starts at `0.01` lots
  on MT5 (step `0.01`, max `100`) and `0.001` units on crypto. Switching risk
  mode seeds a sensible value instead of carrying "5 percent" into "5 lots".
  Covered by `gates.test.ts`.
- [x] T1002 **Leverage is the broker's.** The leverage rows are hidden for an
  MT5 sheet, and execution uses the account leverage from the heartbeat rather
  than the profile's. Adopted positions carry the account leverage too.
- [x] T1003 **A short default sheet.** Essential rules stay visible; the rest
  live behind an Advanced disclosure. The hard risk ceiling is hidden in
  percent mode (it follows the risk per trade) and the entry count is hidden
  unless the mode is a ladder. Labels for the two renamed rows say what they do.
- [x] T1004 **Channel search.** The add-channel picker filters by title or
  `@username` and says when nothing matches.
- [x] T1005 **A minimum lot explains the gap.** `below_min_notional` carries the
  risk of the smallest order and the trade's risk budget, and the denial
  explains both in the owner's language.
- [x] T1006 **A logical default profile.** Owner 1's default is 1% risk, 3%
  ceiling, 10x/20x leverage for crypto, 3 positions, one per symbol, first-only,
  240-minute expiry, shrink/close, 2 daily stops, $5 daily loss cap and a $5,000
  total position cap (one EURUSD minimum lot is about $1,085 notional, so $500
  would block the smallest valid trade). The MT5 account's 1:300 overrides
  leverage.
- [x] T1007 **"Buy" is not a ticker.** An entry-only `#Buy 3774` was parsed as
  `BUY/USDT:USDT`; direction words are now rejected as `no_symbol`.
- [x] T1008 **The full take-profit ladder.** MT5 still holds one TP on the
  position, but the profile's ladder is read again: the executor attaches the
  **last** rung and `TargetManager` closes the earlier rungs at market when
  their price is reached. The TargetShares editor is back on the broker sheet.
  The close order is a `TP` linked to the position leg, so the fills reconciler
  marks that rung filled and trailing reacts to it.

## Acceptance

- The settings sheet on an MT5 route shows no leverage rows and no crypto
  ladder; the note says the broker sets leverage.
- Switching to fixed quantity on MT5 shows `0.01 lots` with a `0.01` step.
- The advanced section contains the risk caps, leverage (crypto), entry mode,
  entries, expiry and margin behaviour.
- Adding a channel with 200+ dialogs is searchable by name and username.
- A trade whose minimum lot risk exceeds the budget explains the two numbers.
- `ruff`, `mypy`, full `pytest`, Mini App typecheck/lint/build and the frontend
  suite pass.

## Evidence

v1.2.0 (tag `913eec9`, CI `48024771607`) shipped this batch. A live Mini App
pass through an SSH tunnel confirmed the MT5 sheet hides leverage, fixed
quantity seeds `0.01 lots`, Advanced holds seven rules, the channel search
filters, and the Signals tab names the source channels. A controlled EURUSD
limit then sized `0.01` lots at the account's 1:300, placed ticket `47646375`,
and was cancelled through the API.

The multi-target restoration was exercised live on trade 45: three TP legs
(`0.02` / `0.01` / `0.02`) were written, the entry attached the last rung, and
`TargetManager` closed TP1 (`0.02`, ticket `47659997`) at market when its price
was reached. The leg became `filled`, the trade moved to `scaling_out`, and the
remaining `0.03` closed through `POST /trades/45/close`.
