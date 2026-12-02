/**
 * The two pieces of arithmetic the app draws conclusions from.
 *
 * `SignalGeometry` decides whether a signal looks worth taking, and
 * `RDistribution` decides whether the system looks like it is working. Both turn
 * numbers into a shape, and a shape is persuasive whether or not it is right --
 * which is exactly why the numbers under them get tested and the pixels do not.
 */

import { describe, expect, it } from 'vitest'

import { geometryOf } from '@/components/chart/SignalGeometry'

describe('signal geometry', () => {
  it('puts the entry a quarter along when reward is three times risk', () => {
    // Risk 2%, reward 6%: the entry sits at 2/(2+6). The split *is* the ratio,
    // which is the whole idea -- a bad signal looks bad before a number is read.
    const geometry = geometryOf({ side: 'long', entry: 100, stop: 98, targets: [106] })

    expect(geometry.valid).toBe(true)
    expect(geometry.entryAt).toBeCloseTo(0.25, 5)
    expect(geometry.ratio).toBeCloseTo(3, 5)
  })

  it('measures a short the same way, against price running the other direction', () => {
    const geometry = geometryOf({ side: 'short', entry: 100, stop: 102, targets: [94] })

    expect(geometry.valid).toBe(true)
    expect(geometry.risk).toBeCloseTo(2, 5)
    expect(geometry.reward).toBeCloseTo(6, 5)
    expect(geometry.ratio).toBeCloseTo(3, 5)
  })

  it('takes its ratio from the first target, not the furthest', () => {
    // The nearest target is the one most likely to fill, so it is the one the
    // ratio should describe. Quoting the furthest would flatter every signal.
    const geometry = geometryOf({
      side: 'long',
      entry: 100,
      stop: 99,
      targets: [101, 110],
    })
    expect(geometry.ratio).toBeCloseTo(1, 5)
    expect(geometry.reward).toBeCloseTo(10, 5)
  })

  it('refuses a stop on the wrong side of the entry', () => {
    // A long whose stop is above its entry is a parse failure or a bad signal.
    // Drawing something anyway would dress it as a normal one.
    expect(geometryOf({ side: 'long', entry: 100, stop: 105, targets: [110] }).valid).toBe(false)
    expect(geometryOf({ side: 'short', entry: 100, stop: 95, targets: [90] }).valid).toBe(false)
  })

  it('refuses a target behind the entry', () => {
    expect(geometryOf({ side: 'long', entry: 100, stop: 98, targets: [99] }).valid).toBe(false)
  })

  it('refuses a signal with no targets at all', () => {
    expect(geometryOf({ side: 'long', entry: 100, stop: 98, targets: [] }).valid).toBe(false)
  })

  it('keeps every position on the bar inside it', () => {
    const geometry = geometryOf({
      side: 'long',
      entry: 100,
      stop: 90,
      targets: [110, 130, 200],
    })
    for (const target of geometry.targets) {
      expect(target.at).toBeGreaterThanOrEqual(0)
      expect(target.at).toBeLessThanOrEqual(1)
    }
    expect(geometry.entryAt).toBeGreaterThan(0)
    expect(geometry.entryAt).toBeLessThan(1)
  })

  it('normalises by percent, so two very different prices compare', () => {
    // A stop 400 below 68,000 and one 0.4 below 68 are the same trade. Comparing
    // by absolute distance would say otherwise.
    const big = geometryOf({ side: 'long', entry: 68000, stop: 66640, targets: [72080] })
    const small = geometryOf({ side: 'long', entry: 68, stop: 66.64, targets: [72.08] })

    expect(big.entryAt).toBeCloseTo(small.entryAt, 6)
    expect(big.ratio).toBeCloseTo(small.ratio, 6)
  })
})
