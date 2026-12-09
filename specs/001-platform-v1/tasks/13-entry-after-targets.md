# 13 - Entry after a target was reached

Short, feature-scoped tasks for the price-moved barrier the owner asked to
disable.

- [x] T1301 **Do not refuse the whole signal at the first target.** The market
  entry no longer raises `price_moved / past_target` when the reference price is
  at or beyond the nearest take-profit.
- [x] T1302 **Drop the rungs the entry already passed.** The planner prunes
  targets on the wrong side of the weighted entry before trimming to the
  profile's `tp_count`; the remaining rungs are validated and laddered as usual.
  A warning names how many were dropped.
- [x] T1303 **No target left is still a trade.** When every target is behind
  the entry, the plan returns with no take-profit and the existing "runs to its
  stop" warning; the entry and the stop are unchanged.
- [x] T1304 **The warning is said in Persian.** Both new warnings have a
  translation pattern.

## Acceptance

- A long whose TP1 is below the entry and TP2/TP3 are above plans TP2/TP3.
- A short whose TP1 is above the entry and TP2 below plans TP2.
- A signal past every target plans the entry and the stop with no target.
- `past_stop` and the adverse-drift check still refuse a market that has left
  the trade behind.
- `ruff`, `mypy`, full `pytest`, Mini App typecheck/build and the frontend suite
  pass.

## Evidence

The barrier was observed on the `FOREX PRO SIGNAL` XAUUSD short of 2026-12-09
03:33 (parsed signal 822): the market was 3765.5 against TP1 3772, TP2 3769 and
TP3 3766, so every target was already behind the entry; the trade was denied
`price_moved / past_target`. The planner tests now cover a partially passed
ladder (keeps the rest) and a fully passed one (runs to the stop).

Live: trade 62 on Aron demo 300165 (2026-12-09) was a EURUSD short whose original
TP1 was above the entry; it opened with the passed rung dropped, `targets: 2`
and the warning "1 target(s) already reached at the entry; dropped", instead of
being denied.
