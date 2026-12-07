/**
 * The pre-trade rules, between the risk profile and the controls that set them.
 *
 * **The screen used to hold its own vocabulary, and all of it was wrong.** The
 * gates sheet shipped with `DEFAULT_GATES`: eleven rules with invented option
 * values -- `'refuse'`, `'first'`, `'long'`, `'percent'` -- none of which the
 * server has ever called them. It read none of them from the profile and its
 * save button popped a success toast without writing anything, so an owner
 * could raise a cap, be told it was saved, and go on trading under the old one.
 *
 * So the values here are the server's own (`deny`, `first_only`, `long_only`,
 * `percent_balance`) and their words come from `/meta/enums`, which is the rule
 * the rest of this client already follows: the vocabulary lives in Python.
 *
 * **A cap of zero is no cap.** `max_total_notional_usd` and the daily loss
 * limit are nullable on the server -- absent means unlimited -- and a stepper
 * has no way to express "absent". Zero does, it is the bottom of the range
 * anyway, and it converts to `null` on the way out. The alternative is a
 * separate switch beside every nullable gate for a state the owner reaches
 * about once.
 */

import type { RiskProfile, RiskProfilePatch } from '@/shared/api/types'

export type GateValue = number | string
export type GateVenue = 'crypto' | 'mt5'

export interface GateSpec {
  /** Copy key under `settings.gates.*`, and the row's identity. */
  key: string
  /** The profile field it writes. */
  field: keyof RiskProfilePatch
  kind: 'number' | 'choice' | 'duration'
  /** For a choice: the `/meta/enums` table that words its options. */
  table?: string
  /** For a duration: the minutes offered, as chips. */
  options?: readonly number[]
  min?: number
  max?: number
  step?: number
  /** Crosses the wire as a decimal string, because money always does. */
  money?: boolean
  /** Zero means "no limit", and is sent as `null`. */
  nullable?: boolean
  /** Copy key for the *value*, when it is not `settings.gates.<key>.value`. */
  valueKey?: string
}

/**
 * What "risk per trade" is a number *of*, which depends entirely on the mode.
 *
 * `risk_value` is one column meaning four things -- `src/domain/risk.py` reads
 * it as a percentage of equity, a USDT budget, a quantity of the coin, or a
 * margin amount that leverage turns into notional. The screen showed `%` for
 * all four. Someone switching to "fixed amount" and setting 1 was told they
 * were risking one percent and was actually risking one USDT, which on a funded
 * account is a hundredth of the position they thought they had asked for.
 *
 * The range moves with it for the same reason: 0.1 to 100 in steps of 0.1 is a
 * sensible percentage and a useless USDT budget.
 */
export function riskValueShape(
  mode: string,
  venue: GateVenue = 'crypto',
): Pick<GateSpec, 'min' | 'max' | 'step' | 'valueKey'> {
  switch (mode) {
    case 'fixed_usd':
      return {
        min: 1,
        max: 100_000,
        step: 5,
        valueKey:
          venue === 'mt5'
            ? 'settings.gates.riskPerTrade.usdBroker'
            : 'settings.gates.riskPerTrade.usd',
      }
    case 'fixed_margin':
      return {
        min: 1,
        max: 100_000,
        step: 5,
        valueKey:
          venue === 'mt5'
            ? 'settings.gates.riskPerTrade.marginBroker'
            : 'settings.gates.riskPerTrade.margin',
      }
    case 'fixed_qty':
      // Quantity is per-symbol and can be very small -- 0.001 BTC is a real
      // size -- so this has the finest step and no unit at all: the unit is
      // whatever coin the signal names.
      return {
        min: 0.001,
        max: 10_000,
        step: 0.001,
        valueKey:
          venue === 'mt5' ? 'settings.gates.riskPerTrade.lots' : 'settings.gates.riskPerTrade.qty',
      }
    default:
      return { min: 0.1, max: 100, step: 0.1, valueKey: 'settings.gates.riskPerTrade.percent' }
  }
}

export const GATES: readonly GateSpec[] = [
  { key: 'riskMode', field: 'risk_mode', kind: 'choice', table: 'risk_mode' },
  {
    key: 'riskPerTrade',
    field: 'risk_value',
    kind: 'number',
    min: 0.1,
    max: 100,
    step: 0.1,
    money: true,
  },
  // The ceiling on one trade's risk. It was not on this screen, and the client
  // set 11% risk per trade under a 3% ceiling they could not see -- every
  // signal on that channel was refused as "risk above the profile ceiling"
  // (2026-09-14). The server now keeps the two consistent in percent mode.
  {
    key: 'maxRisk',
    field: 'max_risk_pct',
    kind: 'number',
    min: 0.5,
    max: 100,
    step: 0.5,
    money: true,
  },
  { key: 'maxLeverage', field: 'max_leverage', kind: 'number', min: 1, max: 125, step: 1 },
  // The leverage a signal that names none is opened at, and where it comes
  // from. These were DB columns with no row on this screen: the seed wrote a
  // hidden 3, a signal without a leverage traded at 3x, and the owner -- who
  // could only see the ceiling above -- concluded 3 came from nowhere.
  {
    key: 'leverageMode',
    field: 'leverage_mode',
    kind: 'choice',
    table: 'leverage_mode',
  },
  { key: 'leverage', field: 'leverage', kind: 'number', min: 1, max: 125, step: 1 },
  { key: 'maxOpen', field: 'max_open_positions', kind: 'number', min: 1, max: 50, step: 1 },
  // One symbol may hold this many positions at once. Beside `maxOpen` because
  // it caps the same thing one level narrower. It rules while «پذیرش سیگنال
  // مشابه» is off; with the switch on, the parallel case skips this cap and
  // the total `maxOpen` is what binds.
  {
    key: 'maxOpenPerSymbol',
    field: 'max_open_positions_per_symbol',
    kind: 'number',
    min: 1,
    max: 20,
    step: 1,
  },
  {
    key: 'notionalCap',
    field: 'max_total_notional_usd',
    kind: 'number',
    min: 0,
    max: 1_000_000,
    step: 100,
    money: true,
    nullable: true,
  },
  {
    key: 'dailyLoss',
    field: 'daily_loss_usd_limit',
    kind: 'number',
    min: 0,
    max: 100_000,
    step: 10,
    money: true,
    nullable: true,
  },
  { key: 'dailyStops', field: 'daily_sl_limit', kind: 'number', min: 0, max: 50, step: 1 },
  { key: 'entryMode', field: 'entry_mode', kind: 'choice', table: 'entry_mode' },
  // Beside the mode it qualifies, because "ladder" without this is a lie: the
  // planner truncates a signal's entries to `max_entries`, so ladder-with-one
  // places exactly the single order `first_only` would have placed. The mode
  // was settable here and this was not, so that was reachable in one tap.
  //
  // The ceiling is 10, the same as the model's CHECK. Changing it also rewrites
  // `entry_allocation`, whose length the database requires to match -- the
  // server does that, in `domain/profile_edit.py`, because the split has no row
  // on this screen and an owner cannot be asked to keep it consistent.
  { key: 'maxEntries', field: 'max_entries', kind: 'number', min: 1, max: 10, step: 1 },
  // How long an entry may rest unfilled before it is cancelled. The client
  // asked for it by name (2026-09-16); the profile had it all along.
  {
    key: 'expiry',
    field: 'signal_expiration_minutes',
    kind: 'duration',
    options: [15, 30, 60, 120, 240, 480, 1440],
  },
  {
    key: 'lowMargin',
    field: 'on_insufficient_margin',
    kind: 'choice',
    table: 'on_insufficient_margin',
  },
  { key: 'unprotected', field: 'on_unprotected', kind: 'choice', table: 'on_unprotected' },
  { key: 'sideFilter', field: 'side_filter', kind: 'choice', table: 'side_filter' },
] as const

/** What a gate currently reads on the profile. */
export function valueOf(spec: GateSpec, profile: RiskProfile): GateValue {
  const raw = profile[spec.field as keyof RiskProfile]
  if (spec.kind === 'choice') return typeof raw === 'string' ? raw : ''
  if (raw === null || raw === undefined) return 0
  const parsed = Number(raw)
  return Number.isFinite(parsed) ? parsed : 0
}

/** Every gate, paired with what the profile says it is right now. */
export function gatesFrom(
  profile: RiskProfile | undefined,
  edited: Record<string, GateValue> = {},
  venue: GateVenue = 'crypto',
): { spec: GateSpec; value: GateValue }[] {
  if (!profile) return []
  // The *pending* mode, not the saved one: switching the mode has to relabel
  // the row under it immediately, or the owner reads the old unit while
  // typing the new number.
  const mode = String(edited.riskMode ?? profile.risk_mode)
  return GATES.map((spec) => {
    let shaped = spec.key === 'riskPerTrade' ? { ...spec, ...riskValueShape(mode, venue) } : spec
    // A broker terminal routinely offers 1:300; the crypto perp ceiling stays
    // at 125. The profile column has no CHECK beyond the API bound.
    if (venue === 'mt5' && (spec.key === 'maxLeverage' || spec.key === 'leverage')) {
      shaped = { ...shaped, max: 500 }
    }
    // The broker account is denominated in USD, not USDT: the two are close in
    // value and not the same thing on the screen that decides position size.
    if (venue === 'mt5' && (spec.key === 'dailyLoss' || spec.key === 'notionalCap')) {
      shaped = { ...shaped, valueKey: `settings.gates.${spec.key}.valueBroker` }
    }
    return { spec: shaped, value: valueOf(spec, profile) }
  })
}

/**
 * The patch for what actually changed, and nothing else.
 *
 * Sending every gate on every save would write the client's whole picture back
 * and silently revert anything altered since it loaded -- by another session,
 * or by the bot. `exclude_unset` on the server is the other half of this.
 */
export function patchFor(
  profile: RiskProfile,
  edited: Record<string, GateValue>,
): RiskProfilePatch {
  const patch: Record<string, unknown> = {}
  for (const spec of GATES) {
    const next = edited[spec.key]
    if (next === undefined) continue
    if (next === valueOf(spec, profile)) continue

    if (spec.kind === 'choice') {
      patch[spec.field] = next
      continue
    }
    const numeric = Number(next)
    if (spec.nullable && numeric === 0) {
      patch[spec.field] = null
      continue
    }
    // Money crosses the wire as a string. A JSON number is a float, and a
    // notional cap that arrived as 999.9999999999999 is a cap nobody set.
    patch[spec.field] = spec.money ? String(numeric) : numeric
  }
  return patch as RiskProfilePatch
}

/**
 * A template's gates, as edits to this form.
 *
 * **It fills the form and saves nothing.** That is the whole difference between
 * a template and the two profile rows this replaced: the owner sees every value
 * it proposes, changes any of them, and taps Save -- or does not, and closes the
 * sheet having changed nothing.
 *
 * Keyed by the server's field name and translated to this screen's row keys, so
 * *what* a template sets stays a server decision. A gate the server sends that
 * this screen has no row for is dropped rather than applied: a rule the owner
 * cannot see moving is a rule they did not agree to. `tests/unit/test_templates.py`
 * fails if that ever happens, so the dropping is a safety net, not the plan.
 */
export function editsFromTemplate(
  gates: Record<string, string | number>,
): Record<string, GateValue> {
  const edits: Record<string, GateValue> = {}
  for (const spec of GATES) {
    const raw = gates[spec.field as string]
    if (raw === undefined || raw === null) continue

    if (spec.kind === 'choice') {
      edits[spec.key] = String(raw)
      continue
    }
    // Decimals arrive as strings -- the money rule, which applies to a
    // percentage for the same reason -- so every number gate parses.
    const numeric = Number(raw)
    if (Number.isFinite(numeric)) edits[spec.key] = numeric
  }
  return edits
}

/** Whether anything is actually different, so Save can stay disabled. */
export function hasChanges(profile: RiskProfile, edited: Record<string, GateValue>): boolean {
  return Object.keys(patchFor(profile, edited)).length > 0
}
