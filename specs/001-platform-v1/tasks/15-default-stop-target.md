# 15 - Default stop and target when the signal carries none

Short, feature-scoped tasks for the owner's request on 2026-12-09: an order
should not go out without a stop or a target; if the channel did not write one,
the profile supplies it in the venue's own unit.

- [x] T1501 **A missing stop is complete, not refused.** The parser hands a
  signal with no stop (or no target) to the planner. A malformed provider price
  -- a JSON number, not a decimal string -- is still refused as `bad_price`.
- [x] T1502 **The profile owns the fallback.** `default_sl_pct`/`default_tp_pct`
  on crypto; `default_sl_pips`/`default_tp_pips` on a broker, using
  `SymbolSpec.pip_size` (0.0001 on a five-digit EURUSD, 0.01 on gold).
  Migration `d1f2a3b4c5e6` adds the three columns.
- [x] T1503 **One target, ahead of the entry.** A signal with no target gets one
  rung at the default distance, sized with the full position. A signal with
  targets keeps them; `use_signal_tp` off replaces them with the default.
- [x] T1504 **The fallback stop uses the fill, not the mark.** The default stop
  is measured from the worst entry of the ladder, so a limit entry below the
  market cannot open beyond its own stop.
- [x] T1505 **The gates show the right unit.** Four Advanced rows, two per
  venue: percent on crypto, pips on MT5, with the broker's own pip size noted in
  the hint. Templates set both pairs so a posture is complete.
- [x] T1506 **The warnings say which default was used.** "no stop in the
  signal; using the profile's 20 pips" / "no target in the signal; using the
  profile's default 40 pips", translated in Persian.

## Acceptance

- A market signal with no stop and no target gets a stop 20 pips away and a
  target 40 pips away on MT5; on a crypto venue, 2% and 3%.
- A limit entry with no stop gets its stop relative to that entry.
- A JSON-number price is refused; a missing price uses the default.
- The gates sheet shows only the routed venue's pair and saves it.
- `ruff`, `mypy`, full `pytest`, Mini App typecheck/tests/build pass.

## Evidence

The migration and planner tests cover the percent and pip paths. Live on Aron
demo 300165 (2026-12-09): a EURUSD long with no stop and no targets opened 0.05
at 1.08785 with SL 1.08585 (20 pips), TP 1.09185 (40 pips) and both "using the
profile's ..." warnings; the venue held the same SL/TP, and the trade closed by
hand at -0.25 gross with 0.36 fees.
