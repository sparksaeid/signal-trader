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

## Acceptance

- A three-rung MT5 ladder sends TP1, TP2 and TP3 in order; TP1 moves the stop to
  the actual entry and TP2 moves it to TP1.
- The last rung that closes the position sends no trailing message.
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
