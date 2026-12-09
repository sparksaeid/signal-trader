# 12 - Take-profit announcements and trailing

Short, feature-scoped tasks for the target-manager fixes.

- [x] T1201 **A target-manager close reacts like any other fill.** The close
  marks its rung filled through `refresh`; the same `OrderUpdates` reaction now
  sends the `tp_hit` message and runs the rung's trailing rule. Before this,
  only the broker's last target (which closes through the reconciler) ever
  announced itself, and TP1/TP2 filled silently while the stop stayed put.
- [x] T1202 **A flat trade has no stop to trail.** The trailing engine refuses a
  rung whose fill left `remaining_qty == 0` (or a closed trade), so the last
  target no longer moves the stop to the previous rung and sends a message about
  a position that has already ended.
- [x] T1203 **The stop reaches a one-TP venue.** The bracket used to return
  "protected" for MT5 without touching the position. It now compares the trade's
  stop and its last target with the venue position and amends both in one
  request; `amend_stop` preserves the attached target instead of clearing it.

## Acceptance

- A three-rung MT5 ladder sends TP1, TP2 and TP3 in order; TP1 moves the stop to
  the actual entry and TP2 moves it to TP1.
- The last rung that closes the position sends no trailing message.
- A trailing or manual stop on a one-TP venue changes the position's stop at the
  venue, not only the trade row, and leaves the attached target in place.
- A manual close still sends its ordinary close message and is not changed by
  this reaction.
- `ruff`, `mypy`, full `pytest`, Mini App typecheck/build and the frontend suite
  pass.

## Evidence

Trade 57 on Aron demo `300165`, 2026-12-09: TP1 (0.02) filled at 05:20:46, TP2
(0.01) at 05:42:23 and TP3 (0.01) at 05:47:19. The only notification was
`tp_hit:57:3`, followed by `trailing_moved` `tp3:sl_to_tp2` and `closed:57`; the
audit log carries `trade.close_requested` for TP1/TP2 but no `trade.stop_trailed`
until TP3. The integration tests for the target-manager reaction and the flat
trailing guard pin both fixes.

Trade 62 on the same demo, later that morning: TP1 (0.03) filled and
`tp_hit:62:1` + `trailing_moved tp1:sl_to_entry` were sent; TP2 (0.02) then hit
and `tp_hit:62:2` + `closed:62` followed with `tp`, `+0.77`, `0.36` fees and
no trailing message for the flat trade.

Trade 63: `bracket.one_tp_amended` moved the venue stop from `1.08770` to
`1.08700` and kept the attached target `1.0861`; `positions_get` confirmed both,
and the position closed by hand at `+0.85` with `0.36` fees. The earlier trade
62 stop had moved only the row because the bracket returned "protected" for a
one-TP venue without comparing the position; the new one-TP sync amends both,
and an integration test uses a fake one-TP position and asserts the amend is
sent once and is a no-op the second time.
