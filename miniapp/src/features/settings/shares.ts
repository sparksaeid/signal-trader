/**
 * Splitting a position across its take-profit targets.
 *
 * **What was wrong with the old control.** Three fixed sliders that rebalanced
 * *everything else* proportionally on every move. Two things followed from that,
 * and the client named both: a signal with four targets could not be described
 * at all, and no individual share could be set to a chosen number -- reach for
 * 30 on the second and the third slid underneath you. A control that cannot
 * express the value you want is not a control, it is a suggestion.
 *
 * **What replaces it.** The count is chosen, and every share is exact:
 *
 * * *Locking.* A locked share is not redistribution's to spend. Lock the ones
 *   you have decided and move the rest; that is how anyone actually fills in an
 *   allocation, a target at a time.
 * * *Clamping instead of silent theft.* When the unlocked remainder cannot
 *   absorb a move, the move stops there. The alternative -- quietly unlocking
 *   something, or letting the sum leave 100 and complaining at save time --
 *   throws away the last thing the owner did.
 * * *Integers.* Shares are whole percent. Rounding drift lands on the largest
 *   unlocked share, where it is proportionally smallest and least visible.
 *
 * The floor is not decoration. Every exchange has a minimum order size, and a
 * leg below it is refused at placement -- which arrives as a failed take-profit
 * on a position that is already open, the worst possible moment to find out.
 */

/** No leg may be smaller than this, so none is refused for size. */
export const MIN_SHARE = 5

/** Two is the fewest that is still a ladder. */
export const MIN_TARGETS = 2

/**
 * Five, because that is what the database allows.
 *
 * `risk_profile` CHECKs `tp_count BETWEEN 1 AND 5`. This said six for as long
 * as the control saved nothing, so the disagreement cost nothing and nothing
 * revealed it; the moment Save started writing, a sixth rung would have been
 * refused by a constraint after the owner had built it, rather than by the
 * button that adds one.
 */
export const MAX_TARGETS = 5

export interface Allocation {
  shares: number[]
  locked: boolean[]
}

/** Sum, for readability at the call sites that check it. */
export function total(shares: number[]): number {
  return shares.reduce((sum, value) => sum + value, 0)
}

/**
 * The most this share could become, given what is locked around it.
 *
 * Every other unlocked leg has to keep at least `MIN_SHARE`, and every locked
 * one keeps exactly what it has. What remains is the ceiling -- and the slider
 * is given it directly, so the thumb simply stops rather than appearing to move
 * and then springing back.
 */
export function ceilingFor(allocation: Allocation, index: number): number {
  const { shares, locked } = allocation
  let reserved = 0
  for (let i = 0; i < shares.length; i++) {
    if (i === index) continue
    reserved += locked[i] ? shares[i] : MIN_SHARE
  }
  return Math.max(MIN_SHARE, 100 - reserved)
}

/**
 * Set one share and take the difference from the unlocked others.
 *
 * Proportionally, so the shape the owner gave the remaining legs survives a
 * change to one of them -- dumping the whole difference on a neighbour would
 * mean every adjustment silently rewrote one other number.
 */
export function setShare(allocation: Allocation, index: number, next: number): Allocation {
  const { shares, locked } = allocation
  const target = Math.round(Math.min(Math.max(next, MIN_SHARE), ceilingFor(allocation, index)))

  const pool = shares.map((_, i) => i).filter((i) => i !== index && !locked[i])
  if (pool.length === 0) return allocation

  const result = [...shares]
  result[index] = target

  const budget =
    100 - target - shares.reduce((sum, v, i) => sum + (locked[i] && i !== index ? v : 0), 0)
  const poolNow = pool.reduce((sum, i) => sum + shares[i], 0)

  // Every pool member keeps the floor; only what sits above it is proportional.
  const spare = Math.max(0, budget - MIN_SHARE * pool.length)
  const poolSpare = Math.max(0, poolNow - MIN_SHARE * pool.length)
  for (const i of pool) {
    const above = Math.max(0, shares[i] - MIN_SHARE)
    result[i] = MIN_SHARE + (poolSpare === 0 ? spare / pool.length : (above / poolSpare) * spare)
  }
  for (const i of pool) result[i] = Math.round(result[i])

  // Integer rounding rarely lands on exactly 100. The remainder goes to the
  // largest unlocked leg, where one percent is the least of anything.
  const drift = 100 - total(result)
  if (drift !== 0) {
    const biggest = pool.reduce((best, i) => (result[i] > result[best] ? i : best), pool[0])
    result[biggest] = Math.max(MIN_SHARE, result[biggest] + drift)
  }

  return { shares: result, locked }
}

/**
 * Add a target.
 *
 * Its share comes out of the *last* leg, which is the one a new rung is being
 * added beyond, and never out of a locked one. If nothing can pay for it the
 * allocation is returned unchanged and the caller's button is already disabled.
 */
export function addTarget(allocation: Allocation): Allocation {
  const { shares, locked } = allocation
  if (shares.length >= MAX_TARGETS) return allocation

  const donors = shares.map((_, i) => i).filter((i) => !locked[i] && shares[i] >= MIN_SHARE * 2)
  if (donors.length === 0) return allocation

  const from = donors[donors.length - 1]
  const next = [...shares, MIN_SHARE]
  next[from] -= MIN_SHARE
  return { shares: next, locked: [...locked, false] }
}

/** Remove a target and give its share back to the unlocked legs, proportionally. */
export function removeTarget(allocation: Allocation, index: number): Allocation {
  const { shares, locked } = allocation
  if (shares.length <= MIN_TARGETS) return allocation

  const shares2 = shares.filter((_, i) => i !== index)
  const locked2 = locked.filter((_, i) => i !== index)
  const open = shares2.map((_, i) => i).filter((i) => !locked2[i])

  // Nothing unlocked left to absorb it: unlock everything rather than return a
  // total that is not 100. The alternative is refusing to delete a row, which
  // is a worse answer to "I have one target too many".
  const receivers = open.length > 0 ? open : shares2.map((_, i) => i)
  const pool = receivers.reduce((sum, i) => sum + shares2[i], 0) || 1
  const budget = 100 - shares2.reduce((sum, v, i) => sum + (receivers.includes(i) ? 0 : v), 0)

  const result = [...shares2]
  for (const i of receivers) result[i] = Math.round((shares2[i] / pool) * budget)

  const drift = 100 - total(result)
  if (drift !== 0) {
    const biggest = receivers.reduce(
      (best, i) => (result[i] > result[best] ? i : best),
      receivers[0],
    )
    result[biggest] += drift
  }

  return {
    shares: result,
    locked: open.length > 0 ? locked2 : locked2.map(() => false),
  }
}

/** Equal shares, with the rounding remainder on the first leg. */
export function equalise(allocation: Allocation): Allocation {
  const n = allocation.shares.length
  const base = Math.floor(100 / n)
  const shares = Array.from({ length: n }, (_, i) => base + (i === 0 ? 100 - base * n : 0))
  return { shares, locked: allocation.locked.map(() => false) }
}

/**
 * Front-loaded: each leg takes about two thirds of the one before it.
 *
 * The shape most laddered exits actually want -- take the most where the odds of
 * getting there are best, and let the far targets ride a smaller remainder.
 */
export function frontLoad(allocation: Allocation): Allocation {
  const n = allocation.shares.length
  const weights = Array.from({ length: n }, (_, i) => 0.66 ** i)
  const sum = weights.reduce((a, b) => a + b, 0)
  const shares = weights.map((w) => Math.max(MIN_SHARE, Math.round((w / sum) * 100)))

  const drift = 100 - total(shares)
  if (drift !== 0) shares[0] = Math.max(MIN_SHARE, shares[0] + drift)
  return { shares, locked: allocation.locked.map(() => false) }
}
