import { describe, expect, it } from 'vitest'

import {
  choicesFor,
  choicesFrom,
  detectMode,
  parseRules,
  presetRules,
  rulesFromChoices,
} from '@/features/settings/trailing'

describe('the trailing presets', () => {
  it('moves the stop to the entry on the first target', () => {
    expect(presetRules('breakeven', 3)).toEqual([{ index: 1, action: 'sl_to_entry' }])
  })

  it('steps the stop one target behind, for every target', () => {
    expect(presetRules('step', 3)).toEqual([
      { index: 1, action: 'sl_to_entry' },
      { index: 2, action: 'sl_to_tp', tp_index: 1 },
      { index: 3, action: 'sl_to_tp', tp_index: 2 },
    ])
  })

  it('never writes more rules than the server accepts', () => {
    expect(presetRules('step', 9)).toHaveLength(5)
  })

  it('is recognised again when read back', () => {
    expect(detectMode(true, presetRules('step', 4), 4)).toBe('step')
    expect(detectMode(true, presetRules('breakeven', 4), 4)).toBe('breakeven')
    expect(detectMode(false, presetRules('step', 4), 4)).toBe('off')
    expect(detectMode(true, [], 4)).toBe('off')
  })

  it('calls the seeded "TP1 to entry, TP2 to TP1" custom on a three-target ladder', () => {
    const seeded = parseRules([
      { on: 'tp', index: 1, action: 'sl_to_entry', offset_pct: '0' },
      { on: 'tp', index: 2, action: 'sl_to_tp', tp_index: 1, min_tp_count: 3 },
    ])
    expect(detectMode(true, seeded, 3)).toBe('custom')
    expect(choicesFrom(seeded, 3)).toEqual(['entry', 'tp1', 'none'])
  })
})

describe('the custom table', () => {
  it('turns "TP1 nothing, TP2 to the entry" into one rule', () => {
    expect(rulesFromChoices(['none', 'entry', 'tp1'])).toEqual([
      { index: 2, action: 'sl_to_entry' },
      { index: 3, action: 'sl_to_tp', tp_index: 1 },
    ])
  })

  it('offers each target only the entry and the targets before it', () => {
    expect(choicesFor(1)).toEqual(['none', 'entry'])
    expect(choicesFor(3)).toEqual(['none', 'entry', 'tp1', 'tp2'])
  })

  it('ignores a stored rule that points forward', () => {
    expect(choicesFrom([{ index: 1, action: 'sl_to_tp', tp_index: 2 }], 2)).toEqual([
      'none',
      'none',
    ])
  })
})
