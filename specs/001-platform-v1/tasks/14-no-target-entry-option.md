# 14 - No-target entry is the profile's choice

Short, feature-scoped tasks for the option the owner asked for on 2026-12-09.

- [x] T1401 **Refuse a fully passed ladder by default.** `risk_profile` gains
  `enter_without_target` (off). The planner drops reached rungs as before; when
  none is left and the option is off, it raises `price_moved /
  all_targets_passed` with the entry price.
- [x] T1402 **The owner can allow a stop-only entry.** The field is exposed in
  `RiskProfileOut`/`RiskProfileUpdate` and mirrored in `RiskSettings`. Turned
  on, the plan returns the entry and stop with no target and the existing
  warning.
- [x] T1403 **The gates sheet has the switch.** It sits in Advanced, reads the
  profile, saves a real boolean, and is translated in both languages.
- [x] T1404 **The refusal explains the option.** `_price_moved` answers
  `all_targets_passed` with the market price and where the switch lives.
- [x] T1405 **A signal that never had a target is unchanged.** The option is
  about rungs the entry passed, not about a channel that never wrote a TP;
  those still open stop-only.

## Acceptance

- A profile at the default refuses a long/short whose every target is behind the
  entry; no trade row beyond the denial is left.
- The same profile with the switch on plans the entry and stop with no target.
- A signal with no take-profit at all still plans a stop-only trade.
- The switch saves `enter_without_target` as a JSON boolean and is a no-op when
  untouched.
- `ruff`, `mypy`, full `pytest`, Mini App typecheck/lint/tests/build pass.

## Evidence

Migration `c9e1f2a3b4d5` adds the column with `false` as the server default.
Planner tests cover the default refusal, the opt-in stop-only plan and the
no-take-profit signal. The Mini App tests cover the switch read/save and the
Advanced row.

Live on Aron demo 300165 (2026-12-09): trade 65 was denied
`price_moved/all_targets_passed` at market 1.0883 against three passed targets.
With the switch on, trade 66 opened 0.05 long at 1.08837, stop 1.08730, no target
legs (`targets: 0`) and the two warnings, then closed by hand at 0.00 gross with
0.36 fees. The switch was restored to false.
