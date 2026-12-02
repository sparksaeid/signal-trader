/**
 * How the trades actually came out, in units of the risk taken.
 *
 * A win rate on its own says almost nothing. Sixty percent wins is excellent at
 * two R and catastrophic at a third of an R, and the two look identical on every
 * summary card ever printed. What separates them is the *shape* of the outcomes,
 * and a shape needs a picture.
 *
 * So: one bar per R bucket, losses to the left of zero and wins to the right,
 * height by count. A working system has a wall at -1R -- stops doing their job,
 * losses capped where they were planned -- and a tail to the right. A system
 * without an edge is symmetric. A system whose stops are not holding has bars
 * *past* -1R, and those are the ones worth finding, because each one is a trade
 * that lost more than it was allowed to.
 *
 * **-1R is drawn as a line, not just a bucket edge.** It is the promise the risk
 * engine makes on every trade, and anything to its left is that promise broken.
 * That is the single most diagnostic thing on this screen.
 */

import { motion } from 'motion/react'
import { useMemo } from 'react'

import { cn } from '@/design/cn'
import { prefersReducedMotion, spring, stagger } from '@/design/motion'
import { useCopy } from '@/shared/i18n/useCopy'

export interface RDistributionProps {
  /** One R multiple per closed trade. */
  values: number[]
  height?: number
  className?: string
}

interface Bucket {
  from: number
  to: number
  /** Stable across languages, so it can key a list the label cannot. */
  key: string
  label: string
  n: number
  losing: boolean
  /** Worse than the risk that was accepted -- a stop that did not hold. */
  beyondPlan: boolean
}

/**
 * Buckets are one R wide in the middle and open-ended at the edges.
 *
 * Equal buckets across the whole range would spend most of the chart on empty space:
 * outcomes cluster between -1 and +3, and the rare -4R is worth one bar rather
 * than four empty ones leading to it.
 */
const EDGES = [-Infinity, -1, 0, 1, 2, 3, Infinity]
//: Each label names the *range* rather than an edge. "-1R" on a bucket holding
//: everything from -1 to 0 reads as "exactly -1R" and undercounts the near-miss
//: losses, which are a different story from the ones that stopped where planned.
const LABELS = ['worse', 'smallLoss', 'smallWin', 'oneToTwo', 'twoToThree', 'beyond'] as const

export function RDistribution({ values, height = 128, className }: RDistributionProps) {
  const c = useCopy()
  const reduced = prefersReducedMotion()

  const buckets = useMemo<Bucket[]>(() => {
    return EDGES.slice(0, -1).map((from, index) => {
      const to = EDGES[index + 1]
      const n = values.filter((value) => value >= from && value < to).length
      return {
        from,
        to,
        key: LABELS[index],
        label: c.t(`chart.rBucket.${LABELS[index]}`),
        n,
        losing: to <= 0,
        beyondPlan: index === 0,
      }
    })
  }, [values, c])

  const tallest = Math.max(...buckets.map((bucket) => bucket.n), 1)
  const broken = buckets[0].n
  //: The plot area, less the room the count labels sit in.
  const plot = Math.max(0, height - 18)
  const bar = (n: number) => Math.round((n / tallest) * plot)

  return (
    <div className={cn('w-full', className)} dir="ltr">
      <div className="flex items-end gap-1.5" style={{ height }}>
        {buckets.map((bucket, index) => (
          <div
            key={bucket.key}
            className="flex h-full min-w-0 flex-1 flex-col items-center justify-end gap-1"
          >
            <span className="text-fg-faint tnum text-[10px]">
              {bucket.n > 0 ? c.n(bucket.n) : ''}
            </span>
            <motion.div
              className={cn(
                'w-full rounded-t-sm',
                bucket.beyondPlan
                  ? 'bg-short'
                  : bucket.losing
                    ? 'bg-short/55'
                    : index === 3
                      ? 'bg-long/55'
                      : 'bg-long',
              )}
              // Pixels, not a percentage. A percentage height resolves against
              // the parent's own height, and the parent here is a content-sized
              // flex column -- so every bar computed a percentage of zero and the
              // whole chart rendered as a row of slivers.
              initial={reduced ? false : { height: 0 }}
              animate={{ height: Math.max(bucket.n > 0 ? 3 : 0, bar(bucket.n)) }}
              transition={{ ...spring.gentle, delay: stagger(index) }}
            />
          </div>
        ))}
      </div>

      {/* The zero line, and the labels under it. */}
      <div className="bg-line mt-1.5 h-px w-full" />
      <div className="mt-1.5 flex gap-1.5">
        {buckets.map((bucket) => (
          <span
            key={bucket.key}
            // The row is LTR so the buckets line up with their bars; each label
            // declares the direction its own words read in. Third time this
            // pairing has been needed: direction is about placement in one place
            // and about language in the other.
            dir={c.textDir}
            className="text-fg-faint min-w-0 flex-1 text-center text-[9px] leading-tight"
          >
            {bucket.label}
          </span>
        ))}
      </div>

      {broken > 0 && (
        <p className="text-short mt-3 text-2xs leading-relaxed">{c.tn('chart.rBroken', broken)}</p>
      )}
    </div>
  )
}
