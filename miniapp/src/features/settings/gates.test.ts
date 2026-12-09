/**
 * The gates, which decide whether money moves.
 *
 * These tests exist because the screen they belong to shipped as a lie: eleven
 * rules with invented option values, read from a local constant, and a save
 * button that popped a success toast without writing anything.
 */

import { describe, expect, it } from 'vitest'

import {
  GATES,
  defaultRiskValue,
  editsFromTemplate,
  gatesFrom,
  hasChanges,
  patchFor,
  riskValueShape,
  valueOf,
} from '@/features/settings/gates'
import en from '@/shared/i18n/locales/en.json'
import fa from '@/shared/i18n/locales/fa.json'
import type { RiskProfile } from '@/shared/api/types'

function profile(overrides: Partial<RiskProfile> = {}): RiskProfile {
  return {
    profile_id: 1,
    name: 'default',
    is_default: true,
    risk_mode: 'percent_balance',
    risk_value: '1',
    max_risk_pct: '2',
    on_insufficient_margin: 'shrink',
    max_margin_utilization_pct: '50',
    leverage_mode: 'fixed',
    leverage: 5,
    max_leverage: 20,
    margin_mode: 'isolated',
    tp_count: 3,
    tp_shares: ['40', '35', '25'],
    use_signal_sl: true,
    use_signal_tp: true,
    enter_without_target: false,
    default_sl_pct: '2',
    default_tp_pct: '3',
    default_sl_pips: '20',
    default_tp_pips: '40',
    default_tp_pcts: ['1', '2', '3'],
    max_sl_distance_pct: '10',
    entry_mode: 'first_only',
    max_entries: 1,
    entry_allocation: ['100'],
    order_type: 'market',
    slippage_bps: 10,
    trailing_enabled: false,
    trailing_rules: [],
    daily_sl_limit: 3,
    daily_loss_usd_limit: null,
    daily_profit_target_usd: null,
    max_open_positions: 5,
    max_open_positions_per_symbol: 1,
    max_total_notional_usd: '1000',
    max_position_notional_usd: null,
    min_notional_usd: null,
    cooldown_seconds_per_symbol: 60,
    on_unprotected: 'close',
    side_filter: 'both',
    on_edit: 'amend',
    signal_expiration_minutes: 60,
    max_signal_age_seconds: 300,
    trade_window_from: 0,
    trade_window_to: 24,
    trade_days: [0, 1, 2, 3, 4, 5, 6],
    timezone: 'Asia/Tehran',
    allow_symbols: [],
    block_symbols: [],
    ...overrides,
  }
}

describe('the gates', () => {
  it('reads every rule off the profile rather than a local default', () => {
    // The defect this file exists for: the sheet held `DEFAULT_GATES` and
    // showed 20x to an owner whose profile said 10x.
    const rows = gatesFrom(profile({ max_leverage: 10, max_open_positions: 2 }))
    const byKey = Object.fromEntries(rows.map((row) => [row.spec.key, row.value]))

    expect(byKey.maxLeverage).toBe(10)
    expect(byKey.maxOpen).toBe(2)
    expect(byKey.riskMode).toBe('percent_balance')
  })

  it('sends only what changed', () => {
    // A profile has forty-odd fields and this sheet edits eleven. Sending all
    // of them would revert anything altered since the screen loaded.
    const p = profile()
    const patch = patchFor(p, { maxLeverage: 10, maxOpen: 5, riskMode: 'percent_balance' })

    expect(patch).toEqual({ max_leverage: 10 })
  })

  it('sends money as a string, never as a JSON number', () => {
    const patch = patchFor(profile(), { notionalCap: 2500 })
    expect(patch.max_total_notional_usd).toBe('2500')
  })

  it('sends the enter-without-target switch as a boolean, not a number', () => {
    const spec = GATES.find((g) => g.key === 'enterWithoutTarget')!
    expect(spec.group).toBe('advanced')
    expect(valueOf(spec, profile({ enter_without_target: true }))).toBe(true)
    expect(patchFor(profile(), { enterWithoutTarget: true })).toEqual({
      enter_without_target: true,
    })
  })

  it('applies a template switch as a boolean, not as 0/1', () => {
    const edits = editsFromTemplate({ enter_without_target: true })
    expect(edits.enterWithoutTarget).toBe(true)
  })

  it('turns a cap of zero into no cap at all', () => {
    // Nullable on the server, and a stepper cannot express "absent". Zero is
    // the bottom of the range and it means the same thing.
    const patch = patchFor(profile(), { notionalCap: 0 })
    expect(patch.max_total_notional_usd).toBeNull()
  })

  it('shows a cap that is absent as zero rather than as the minimum', () => {
    // Reading `null` as the stepper's floor would draw "no limit" as a very
    // small limit, which is the opposite rule.
    expect(
      valueOf(
        GATES.find((g) => g.key === 'dailyLoss')!,
        profile(),
      ),
    ).toBe(0)
  })

  it('keeps Save disabled until something is actually different', () => {
    const p = profile()
    expect(hasChanges(p, { maxLeverage: 20 })).toBe(false)
    expect(hasChanges(p, { maxLeverage: 21 })).toBe(true)
  })

  it('uses the server vocabulary for every choice, not an invented one', () => {
    // The originals were 'refuse', 'first', 'long', 'percent'. The server has
    // never called them any of those, so a save would have been a 422 -- if the
    // button had sent anything at all.
    const choices = GATES.filter((gate) => gate.kind === 'choice')
    expect(choices.length).toBeGreaterThan(0)
    for (const gate of choices) {
      expect(gate.table, `${gate.key} must take its words from /meta/enums`).toBeTruthy()
    }
  })

  it('has no rows at all before the profile has loaded', () => {
    // Rather than eleven rows of plausible defaults that are nobody's settings.
    expect(gatesFrom(undefined)).toEqual([])
  })
})

describe('risk per trade', () => {
  /**
   * `risk_value` is one column meaning four different things.
   *
   * `src/domain/risk.py` reads it as a percentage of equity, a USDT budget, a
   * quantity of the coin, or a margin amount. The screen showed `%` for all
   * four, so switching to "fixed amount" and setting 1 told the owner they
   * were risking one percent while the bot risked one USDT.
   */
  it('is labelled by the mode, not always as a percentage', () => {
    const unit = (mode: string) => riskValueShape(mode).valueKey
    expect(unit('percent_balance')).toBe('settings.gates.riskPerTrade.percent')
    expect(unit('fixed_usd')).toBe('settings.gates.riskPerTrade.usd')
    expect(unit('fixed_margin')).toBe('settings.gates.riskPerTrade.margin')
    expect(unit('fixed_qty')).toBe('settings.gates.riskPerTrade.qty')
  })

  it('gives each mode a range that mode can actually use', () => {
    // 0.1 to 100 in steps of 0.1 is a sensible percentage and a useless USDT
    // budget -- a hundred-dollar ceiling on a funded account.
    expect(riskValueShape('fixed_usd').max).toBeGreaterThan(1000)
    expect(riskValueShape('percent_balance').max).toBe(100)
    // A quantity can legitimately be tiny: 0.001 BTC is a real position.
    expect(riskValueShape('fixed_qty').step).toBeLessThan(0.01)
  })

  it('relabels from the pending mode, before anything is saved', () => {
    // Otherwise the owner reads the old unit while typing the new number,
    // which is the same wrong-by-one-hundred mistake one step later.
    const rows = gatesFrom(profile({ risk_mode: 'percent_balance' }), { riskMode: 'fixed_usd' })
    const row = rows.find((r) => r.spec.key === 'riskPerTrade')
    expect(row?.spec.valueKey).toBe('settings.gates.riskPerTrade.usd')
  })

  it('every unit it can ask for exists in the catalogue', () => {
    // A missing one renders as the literal key next to a number the owner is
    // about to trade with.
    for (const mode of ['percent_balance', 'fixed_usd', 'fixed_margin', 'fixed_qty']) {
      const key = riskValueShape(mode).valueKey!.split('.').slice(1)
      let node: unknown = en.settings
      for (const part of key) node = (node as Record<string, unknown>)[part]
      expect(typeof node, `${mode} has no unit copy`).toBe('string')
    }
  })
})

describe('the venue the account belongs to', () => {
  /**
   * One sheet, two venues. A broker sizes in lots against a contract spec and
   * carries a single take-profit; a perp sizes in contracts and can ladder
   * across three targets. The rules are the same fields, but the ranges and
   * units are not interchangeable.
   */
  it('calls a fixed quantity lots on a broker account', () => {
    expect(riskValueShape('fixed_qty', 'mt5').valueKey).toBe('settings.gates.riskPerTrade.lots')
    expect(riskValueShape('fixed_qty').valueKey).toBe('settings.gates.riskPerTrade.qty')
  })

  it('hides leverage rows on a broker account', () => {
    // A broker sets leverage on the account; `order_send` has no leverage
    // field. Showing a per-trade ceiling there is a control that does nothing.
    const keys = gatesFrom(profile(), {}, 'mt5').map((row) => row.spec.key)
    expect(keys).not.toContain('maxLeverage')
    expect(keys).not.toContain('leverageMode')
    expect(keys).not.toContain('leverage')

    const crypto = gatesFrom(profile(), {}, 'crypto')
    expect(crypto.find((row) => row.spec.key === 'maxLeverage')!.spec.max).toBe(125)
  })

  it('starts a broker fixed quantity at one minimum lot', () => {
    const shape = riskValueShape('fixed_qty', 'mt5')
    expect(shape.min).toBe(0.01)
    expect(shape.step).toBe(0.01)
    expect(shape.max).toBe(100)
    expect(defaultRiskValue('fixed_qty', 'mt5')).toBe(0.01)
    expect(defaultRiskValue('fixed_qty', 'crypto')).toBe(0.001)
    expect(defaultRiskValue('percent_balance', 'mt5')).toBe(1)
  })

  it('hides the hard ceiling in percent mode and the entry count without a ladder', () => {
    const percent = gatesFrom(profile({ risk_mode: 'percent_balance', entry_mode: 'first_only' }))
    const keys = percent.map((row) => row.spec.key)
    expect(keys).not.toContain('maxRisk')
    expect(keys).not.toContain('maxEntries')

    const fixed = gatesFrom(profile({ risk_mode: 'fixed_qty', entry_mode: 'ladder' }))
    expect(fixed.map((row) => row.spec.key)).toEqual(
      expect.arrayContaining(['maxRisk', 'maxEntries']),
    )
  })

  it('asks for a lot-unit label that both languages have', () => {
    for (const locale of [en, fa]) {
      expect(locale.settings.gates.riskPerTrade.lots).toContain('{{n}}')
    }
  })

  it('says dollars, not tether, on a broker account', () => {
    // A broker balance is USD. The two trade near parity and are not the same
    // unit on the row that decides how much money is at risk.
    expect(riskValueShape('fixed_usd', 'mt5').valueKey).toBe(
      'settings.gates.riskPerTrade.usdBroker',
    )
    expect(riskValueShape('fixed_margin', 'mt5').valueKey).toBe(
      'settings.gates.riskPerTrade.marginBroker',
    )
    const rows = gatesFrom(profile(), {}, 'mt5')
    expect(rows.find((row) => row.spec.key === 'dailyLoss')!.spec.valueKey).toBe(
      'settings.gates.dailyLoss.valueBroker',
    )
    expect(rows.find((row) => row.spec.key === 'notionalCap')!.spec.valueKey).toBe(
      'settings.gates.notionalCap.valueBroker',
    )
    for (const locale of [en, fa]) {
      expect(locale.settings.gates.riskPerTrade.usdBroker).toContain('{{n}}')
      expect(locale.settings.gates.riskPerTrade.marginBroker).toContain('{{n}}')
      expect(locale.settings.gates.dailyLoss.valueBroker).toContain('{{n}}')
      expect(locale.settings.gates.notionalCap.valueBroker).toContain('{{n}}')
    }
  })
})

describe('changing the risk mode', () => {
  /**
   * Switching the mode changes what the number under it *is*, so a value that
   * was ordinary under the old mode can be impossible under the new one: half
   * a percent is a normal risk setting, half a USDT is not a budget anybody
   * typed on purpose -- and the stepper's own minimum for that mode says so.
   *
   * Asserted on the shapes rather than through the sheet, because the property
   * is arithmetic and the sheet is where it is applied.
   */
  it('leaves a percentage value outside the range a USDT budget allows', () => {
    const percent = riskValueShape('percent_balance')
    const usd = riskValueShape('fixed_usd')
    const carried = 0.5 // an ordinary "half a percent"

    expect(carried).toBeGreaterThanOrEqual(percent.min!)
    expect(carried, 'this is what makes the clamp necessary').toBeLessThan(usd.min!)
  })

  it('has a floor for every mode, so there is always something to clamp to', () => {
    for (const mode of ['percent_balance', 'fixed_usd', 'fixed_margin', 'fixed_qty']) {
      const shape = riskValueShape(mode)
      expect(shape.min, `${mode} has no minimum`).toBeGreaterThan(0)
      expect(shape.max).toBeGreaterThan(shape.min!)
    }
  })
})
