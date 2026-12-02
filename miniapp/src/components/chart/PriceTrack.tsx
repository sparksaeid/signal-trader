/**
 * One position, read in a glance.
 *
 * The question a trader asks about an open position is never "what is the mark
 * price". It is *how far am I from being stopped out, and how far from the next
 * target* -- and that is a distance, not a number. A row of figures makes the
 * reader do the arithmetic; this makes the arithmetic the picture.
 *
 * **The track is oriented by outcome, not by price.** Left is always the stop
 * and right is always the furthest target, for a long and a short alike. That
 * means a short's track runs against price order, which is deliberate: it makes
 * every position on the screen comparable at a glance, and "am I winning" is a
 * question about outcome, not about which way the number moves. The equity chart
 * keeps real time order for the opposite reason -- there, the axis *is* the
 * information.
 *
 * Everything else follows from that one decision:
 *
 * * the loss zone (stop to entry) is washed red, the profit zone (entry to the
 *   last target) washed green, so the split is visible before anything is read;
 * * a filled target keeps its tick, because money that has arrived is a fact;
 * * the stop carries a **break-even flag** when it has moved past entry, which is
 *   the difference between a position that can still lose the planned amount and
 *   one that cannot -- the single most valuable bit on the card;
 * * the marker springs to its new position rather than jumping, so a price
 *   update is legible as movement instead of as a redraw.
 */

import { motion } from 'motion/react'
import { useMemo } from 'react'

import { cn } from '@/design/cn'
import { prefersReducedMotion, spring } from '@/design/motion'
import { useCopy } from '@/shared/i18n/useCopy'

export interface PriceTrackProps {
  side: 'long' | 'short'
  entry: number
  stop: number
  mark: number
  /** In ladder order, nearest first. */
  targets: { price: number; filled: boolean }[]
  className?: string
}

/** Where a price sits on the outcome axis, 0 = the stop, 1 = the last target. */
function project(price: number, stop: number, last: number, side: 'long' | 'short'): number {
  const span = side === 'long' ? last - stop : stop - last
  if (span === 0) return 0
  const travelled = side === 'long' ? price - stop : stop - price
  return Math.max(0, Math.min(1, travelled / span))
}

export function PriceTrack({ side, entry, stop, mark, targets, className }: PriceTrackProps) {
  const c = useCopy()
  const reduced = prefersReducedMotion()

  const geometry = useMemo(() => {
    const last = targets.length ? targets[targets.length - 1].price : entry
    const at = (price: number) => project(price, stop, last, side)
    return {
      entry: at(entry),
      mark: at(mark),
      targets: targets.map((target) => ({ ...target, at: at(target.price) })),
      /**
       * How far the price actually got, which is not where it is.
       *
       * A filled take-profit is a *record* that the market traded there -- it is
       * the only reason the order could have filled. So the furthest filled
       * target is a lower bound on the peak, and it is derivable from data the
       * card already has.
       *
       * Without it the track lies by omission, and the client caught it on a
       * SOL position: two rungs paid out at 188 and 194 while the price sat back
       * at 184, so the green bar stopped short of two green ticks. Both halves
       * were true, of two different moments, and only one of them was drawn.
       */
      reached: targets.reduce(
        (furthest, target) => (target.filled ? Math.max(furthest, at(target.price)) : furthest),
        at(mark),
      ),
      // A stop that has passed entry cannot lose the planned amount any more.
      // For a long that means stop >= entry; for a short, stop <= entry.
      breakEven: side === 'long' ? stop >= entry : stop <= entry,
      winning: side === 'long' ? mark >= entry : mark <= entry,
    }
  }, [side, entry, stop, mark, targets])

  const tone = geometry.winning ? 'var(--long)' : 'var(--short)'

  return (
    // `pt-3.5` reserves the break-even flag's line whether or not it is there,
    // so a stop moving to break-even does not shove the rail down a row.
    <div className={cn('relative pt-3.5', className)} dir="ltr" aria-hidden>
      {/* The rail. Two washes rather than one, so the loss half and the profit
          half are distinguishable before any tick is read. */}
      <div className="relative h-1.5 w-full overflow-hidden rounded-full">
        <span
          className="bg-short-wash absolute inset-y-0 left-0"
          style={{ right: `${(1 - geometry.entry) * 100}%` }}
        />
        <span
          className="bg-long-wash absolute inset-y-0 right-0"
          style={{ left: `${geometry.entry * 100}%` }}
        />

        {/* How far it got. Pale, and underneath everything, because it is
            history rather than state -- but drawn, because a position whose
            targets have paid out has been somewhere the live marker cannot
            show, and leaving that out is what made two filled rungs look like
            a rendering fault. */}
        {geometry.reached > geometry.mark && (
          <motion.span
            className="bg-long/25 absolute inset-y-0 rounded-full"
            style={{ left: `${geometry.entry * 100}%` }}
            initial={reduced ? false : { width: 0 }}
            animate={{ width: `${Math.max(0, geometry.reached - geometry.entry) * 100}%` }}
            transition={spring.gentle}
          />
        )}

        {/* Progress from entry toward the target the position is heading for.
            Only drawn while winning: a losing position filling a green bar
            backwards would be the wrong story told confidently. */}
        {geometry.winning && (
          <motion.span
            className="bg-long absolute inset-y-0 rounded-full"
            style={{ left: `${geometry.entry * 100}%` }}
            initial={reduced ? false : { width: 0 }}
            animate={{ width: `${Math.max(0, geometry.mark - geometry.entry) * 100}%` }}
            transition={spring.gentle}
          />
        )}
        {!geometry.winning && (
          <motion.span
            className="bg-short absolute inset-y-0 rounded-full"
            style={{ right: `${(1 - geometry.entry) * 100}%` }}
            initial={reduced ? false : { width: 0 }}
            animate={{ width: `${Math.max(0, geometry.entry - geometry.mark) * 100}%` }}
            transition={spring.gentle}
          />
        )}
      </div>

      {/* Targets. A filled one keeps its tick -- money that arrived is a fact,
          and facts should look settled. */}
      {geometry.targets.map((target, index) => (
        <motion.span
          key={index}
          className={cn(
            'absolute top-3.5 h-1.5 w-[3px] -translate-x-1/2 rounded-full',
            target.filled ? 'bg-long' : 'bg-line-strong',
          )}
          style={{ left: `${target.at * 100}%` }}
          initial={reduced ? false : { scaleY: 0 }}
          animate={{ scaleY: target.filled ? 1.9 : 1 }}
          transition={{ ...spring.standard, delay: 0.05 * index }}
        />
      ))}

      {/* Entry: a hairline, not a dot. It is a reference, not a value. */}
      <span
        className="bg-fg-faint absolute top-2.5 h-3.5 w-px -translate-x-1/2"
        style={{ left: `${geometry.entry * 100}%` }}
      />

      {/* The mark. The only thing on this track that moves, so it is the only
          thing that springs. */}
      <motion.span
        className="absolute top-[11px] size-3 -translate-x-1/2 rounded-full border-2"
        style={{ borderColor: tone, background: 'var(--surface-1)' }}
        initial={false}
        animate={{ left: `${geometry.mark * 100}%` }}
        transition={reduced ? { duration: 0 } : spring.gentle}
      />

      {/* The break-even flag, on the stop end. Present only when it is true,
          because its whole value is that it is unusual. */}
      {geometry.breakEven && (
        <motion.span
          // The track is LTR for placement; this word declares the direction it
          // reads in. One word usually survives bidi on its own, but "usually" is
          // how the other three direction bugs got shipped.
          dir={c.textDir}
          className="bg-long/15 text-long absolute top-0 left-0 rounded-sm px-1.5 text-[9px] leading-[14px] font-medium"
          initial={reduced ? false : { opacity: 0, y: 3 }}
          animate={{ opacity: 1, y: 0 }}
          transition={spring.snappy}
        >
          {c.t('chart.breakEven')}
        </motion.span>
      )}
    </div>
  )
}
