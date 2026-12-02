/**
 * A signal's risk and reward, drawn to scale.
 *
 * A signal is not a position: there is no mark price and nothing has happened
 * yet, so `PriceTrack`'s question -- how far from the stop, how far to the next
 * target -- does not apply. The question a signal answers is different and
 * simpler: **is this worth taking**. That is one ratio, and it is a shape.
 *
 * So the bar is drawn from the entry, with the distance to the stop on one side
 * and the distance to each target on the other, **both to the same scale**. The
 * entry therefore does not sit in the middle: it sits at `risk / (risk +
 * reward)`, which means the split *is* the reward-to-risk ratio. A signal
 * risking two percent to make six puts its entry a quarter of the way along, and
 * a signal risking six to make two puts it three quarters along -- and the
 * second one is visibly bad before a single number is read.
 *
 * That is the whole point. The reference project's owner had to compute this in
 * their head for every message; here it is the first thing the eye lands on.
 *
 * **Percent move, not price.** A stop 400 dollars below a 68,000 entry and one
 * 40 cents below a 3.20 entry are the same trade, and comparing them by absolute
 * distance would say otherwise. Everything here is normalised against the entry.
 */

import { motion } from 'motion/react'
import { useMemo } from 'react'

import { cn } from '@/design/cn'
import { prefersReducedMotion, spring } from '@/design/motion'
import { useCopy } from '@/shared/i18n/useCopy'

export interface SignalGeometryProps {
  side: 'long' | 'short'
  entry: number
  stop: number
  /** In ladder order, nearest first. */
  targets: number[]
  className?: string
}

export interface Geometry {
  /** Percent move from entry to the stop. Always positive. */
  risk: number
  /** Percent move from entry to the furthest target. Always positive. */
  reward: number
  /** Reward-to-risk against the *first* target -- the one most likely to fill. */
  ratio: number
  /** Where the entry sits along the bar, 0 to 1. */
  entryAt: number
  targets: { at: number; ratio: number }[]
  valid: boolean
}

export function geometryOf({
  side,
  entry,
  stop,
  targets,
}: Omit<SignalGeometryProps, 'className'>): Geometry {
  const sign = side === 'long' ? 1 : -1
  const risk = (sign * (entry - stop)) / entry
  const rewards = targets.map((target) => (sign * (target - entry)) / entry)
  const reward = rewards.length ? Math.max(...rewards) : 0

  // A stop on the wrong side of the entry, or a target behind it, is a parse
  // failure or a bad signal. Either way there is no geometry to draw, and
  // drawing something anyway would dress a broken signal as a normal one.
  const valid = risk > 0 && reward > 0

  const span = risk + reward || 1
  return {
    risk: risk * 100,
    reward: reward * 100,
    ratio: rewards.length && risk > 0 ? rewards[0] / risk : 0,
    entryAt: risk / span,
    targets: rewards.map((value) => ({
      at: (risk + value) / span,
      ratio: risk > 0 ? value / risk : 0,
    })),
    valid,
  }
}

export function SignalGeometry({ side, entry, stop, targets, className }: SignalGeometryProps) {
  const geometry = useMemo(
    () => geometryOf({ side, entry, stop, targets }),
    [side, entry, stop, targets],
  )
  const c = useCopy()
  const reduced = prefersReducedMotion()

  if (!geometry.valid) {
    return (
      <div
        className={cn('bg-short-wash text-short rounded-sm px-2.5 py-1.5 text-[10px]', className)}
      >
        {c.t('chart.geometryInvalid')}
      </div>
    )
  }

  return (
    <div className={cn('relative', className)} dir="ltr" aria-hidden>
      <div className="relative h-2 w-full overflow-hidden rounded-full">
        {/* Risk, from the stop to the entry. Drawn first and darkest, because
            it is the part that is certain if the trade goes wrong. */}
        <motion.span
          className="bg-short absolute inset-y-0 left-0 rounded-l-full"
          initial={reduced ? false : { width: 0 }}
          animate={{ width: `${geometry.entryAt * 100}%` }}
          transition={spring.gentle}
        />
        {/* Reward, entry to the furthest target. Stepped so each rung of the
            ladder is visible rather than implied by one long block. */}
        <motion.span
          className="bg-long/35 absolute inset-y-0 right-0 rounded-r-full"
          style={{ left: `${geometry.entryAt * 100}%` }}
          initial={reduced ? false : { opacity: 0 }}
          animate={{ opacity: 1 }}
          transition={{ ...spring.gentle, delay: 0.1 }}
        />
      </div>

      {geometry.targets.map((target, index) => (
        <motion.span
          key={index}
          className="bg-long absolute top-0 h-2 w-[3px] -translate-x-1/2 rounded-full"
          style={{ left: `${target.at * 100}%` }}
          initial={reduced ? false : { scaleY: 0 }}
          animate={{ scaleY: 1 }}
          transition={{ ...spring.standard, delay: 0.14 + index * 0.05 }}
        />
      ))}

      {/* The entry. A hairline through the whole bar, because it is the origin
          both sides are measured from. */}
      <span
        className="bg-fg absolute -top-1 h-4 w-px -translate-x-1/2"
        style={{ left: `${geometry.entryAt * 100}%` }}
      />
    </div>
  )
}
