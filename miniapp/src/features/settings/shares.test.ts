/**
 * The one invariant this control exists to hold: **the shares sum to 100.**
 *
 * A settings screen that can hold an impossible value and complains at save
 * time has already thrown away the work. So every operation here is checked for
 * the sum, for the floor, and for the promise the locks make -- that a share you
 * have decided is not redistribution's to spend.
 */

import { describe, expect, it } from 'vitest'

import {
  MAX_TARGETS,
  MIN_SHARE,
  MIN_TARGETS,
  addTarget,
  ceilingFor,
  equalise,
  frontLoad,
  removeTarget,
  setShare,
  total,
} from '@/features/settings/shares'

const open = (shares: number[]) => ({ shares, locked: shares.map(() => false) })

describe('the sum is always a hundred', () => {
  it('holds after any single move', () => {
    for (const next of [5, 12, 33, 47, 60, 88, 95]) {
      for (const index of [0, 1, 2]) {
        const after = setShare(open([40, 35, 25]), index, next)
        expect(total(after.shares), `share ${index} -> ${next}`).toBe(100)
      }
    }
  })

  it('holds for every count from one to five', () => {
    for (let n = MIN_TARGETS; n <= MAX_TARGETS; n++) {
      const start = equalise(open(Array.from({ length: n }, () => 0)))
      expect(total(start.shares)).toBe(100)
      expect(total(setShare(start, 0, 61).shares)).toBe(100)
      expect(total(frontLoad(start).shares)).toBe(100)
    }
  })

  it('holds after adding and after removing', () => {
    let allocation = open([40, 35, 25])
    for (let i = 3; i < MAX_TARGETS; i++) {
      allocation = addTarget(allocation)
      expect(total(allocation.shares), `after adding #${i + 1}`).toBe(100)
    }
    while (allocation.shares.length > MIN_TARGETS) {
      allocation = removeTarget(allocation, allocation.shares.length - 1)
      expect(total(allocation.shares), 'after removing').toBe(100)
    }
  })
})

describe('no leg falls below the exchange floor', () => {
  it('refuses to drive another leg under the minimum', () => {
    // 95 on the first would leave 5 to split between two legs.
    const after = setShare(open([40, 35, 25]), 0, 95)
    expect(Math.min(...after.shares)).toBeGreaterThanOrEqual(MIN_SHARE)
    expect(after.shares[0]).toBe(100 - MIN_SHARE * 2)
  })

  it('reports that ceiling before the drag rather than after it', () => {
    // The slider is given this as its max, so the thumb stops instead of
    // springing back -- a control that moves and then undoes itself reads as
    // broken even when the number it lands on is right.
    expect(ceilingFor(open([40, 35, 25]), 0)).toBe(90)
    expect(ceilingFor(open([40, 35, 25, 10]), 0)).toBe(85)
  })

  it('clamps a value below the floor up to it', () => {
    expect(setShare(open([40, 35, 25]), 1, 0).shares[1]).toBe(MIN_SHARE)
  })
})

describe('a locked share is not redistribution to spend', () => {
  it('leaves locked legs at exactly their value', () => {
    const allocation = { shares: [40, 35, 25], locked: [false, true, false] }
    const after = setShare(allocation, 0, 60)
    expect(after.shares[1]).toBe(35)
    expect(after.shares[0]).toBe(60)
    expect(total(after.shares)).toBe(100)
  })

  it('lowers the ceiling to account for what is locked', () => {
    const allocation = { shares: [40, 35, 25], locked: [false, true, false] }
    // 100 less the locked 35, less the floor the third leg keeps.
    expect(ceilingFor(allocation, 0)).toBe(60)
  })

  it('refuses the move entirely when everything else is locked', () => {
    const allocation = { shares: [40, 35, 25], locked: [false, true, true] }
    expect(setShare(allocation, 0, 70)).toBe(allocation)
  })

  it('never pays for a new target out of a locked leg', () => {
    const allocation = { shares: [40, 35, 25], locked: [true, false, false] }
    const after = addTarget(allocation)
    expect(after.shares[0]).toBe(40)
    expect(total(after.shares)).toBe(100)
  })
})

describe('the shape survives a change to one leg', () => {
  it('keeps the others in proportion rather than dumping on a neighbour', () => {
    // 35 and 25 are 58/42 of what is left; they should stay near that split.
    const after = setShare(open([40, 35, 25]), 0, 20)
    const [, second, third] = after.shares
    expect(second).toBeGreaterThan(third)
    expect(second / third).toBeCloseTo(35 / 25, 0)
  })
})

describe('the bounds hold', () => {
  it('will not add past the maximum', () => {
    let allocation = equalise(open(Array.from({ length: MAX_TARGETS }, () => 0)))
    expect(addTarget(allocation)).toBe(allocation)
    // ...and one below it still adds.
    allocation = equalise(open(Array.from({ length: MAX_TARGETS - 1 }, () => 0)))
    expect(addTarget(allocation).shares).toHaveLength(MAX_TARGETS)
  })

  it('will not remove past the minimum', () => {
    const allocation = equalise(open(Array.from({ length: MIN_TARGETS }, () => 0)))
    expect(removeTarget(allocation, 0)).toBe(allocation)
  })
})

describe('the presets are shapes, not noise', () => {
  it('equalise gives every leg the same share, give or take the remainder', () => {
    const { shares } = equalise(open([70, 20, 10]))
    expect(Math.max(...shares) - Math.min(...shares)).toBeLessThanOrEqual(2)
  })

  it('frontLoad descends', () => {
    const { shares } = frontLoad(open([20, 20, 20, 20, 20]))
    for (let i = 1; i < shares.length; i++) {
      expect(shares[i]).toBeLessThanOrEqual(shares[i - 1])
    }
    expect(total(shares)).toBe(100)
  })
})
