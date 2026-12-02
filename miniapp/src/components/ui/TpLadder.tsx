/**
 * The take-profit ladder, and the stop marker beside it.
 *
 * This is the densest single control in the app: it answers "how much of this
 * position is still open", "how many targets have filled", "where is the stop"
 * and "is the stop past entry yet" in one glance, without a number being read.
 *
 * **A filled leg settles with a small overshoot.** Money that has arrived should
 * feel like it landed -- confident, not playful. The tick that remains is the
 * point: a filled target is a *fact*, and facts should look settled rather than
 * animated.
 *
 * **The break-even marker is the most important glyph here.** A stop that has
 * moved past entry is the difference between a position that can still lose the
 * planned amount and one that cannot, and the owner should be able to see which
 * without opening anything.
 */

import { motion } from 'motion/react'

import { cn } from '@/design/cn'
import { prefersReducedMotion, spring } from '@/design/motion'

export interface TpLadderProps {
  /** How many take-profit legs the plan has. */
  total: number
  /** How many have filled. */
  done: number
  /** Fraction of the original size still open, 0 to 1. */
  remaining?: number
  /** The stop has moved from where it started -- usually to break-even or better. */
  trailed?: boolean
  /** The venue has acknowledged the stop. False is the loudest thing on a card. */
  protected?: boolean
  className?: string
}

export function TpLadder({
  total,
  done,
  remaining,
  trailed = false,
  protected: isProtected = true,
  className,
}: TpLadderProps) {
  const steps = Math.max(total, 1)
  const reduced = prefersReducedMotion()

  return (
    <div className={cn('flex items-center gap-2', className)}>
      {/* The stop, on the left of the ladder because that is where a loss is. */}
      <span
        aria-hidden
        className={cn(
          'h-4 w-1 shrink-0 rounded-full',
          !isProtected ? 'bg-short' : trailed ? 'bg-long' : 'bg-fg-faint',
        )}
        title={!isProtected ? 'unprotected' : trailed ? 'moved' : 'stop'}
      />

      <div className="flex flex-1 items-center gap-1">
        {Array.from({ length: steps }, (_, index) => {
          const filled = index < done
          return (
            <div key={index} className="relative h-1.5 flex-1 overflow-hidden rounded-full">
              <div className="bg-surface-3 absolute inset-0" />
              <motion.div
                className="bg-long absolute inset-y-0 start-0"
                initial={false}
                animate={{ width: filled ? '100%' : '0%' }}
                transition={
                  reduced
                    ? { duration: 0 }
                    : // Overshoot, but a small and confident one: enough to feel
                      // like something landed, not enough to look like a game.
                      { ...spring.snappy, bounce: 0.28 }
                }
              />
            </div>
          )
        })}
      </div>

      <span className="text-fg-faint tnum shrink-0 text-2xs">
        {done}/{total}
      </span>

      {remaining !== undefined ? (
        <span className="text-fg-faint tnum shrink-0 text-2xs">{Math.round(remaining * 100)}%</span>
      ) : null}
    </div>
  )
}

/**
 * A meter, for exposure against a cap.
 *
 * Turns amber and then red as it fills, which is the one place a colour that is
 * neither the accent nor a P&L is allowed: this is a warning about a limit, not
 * a statement about money.
 */
export function Meter({
  value,
  max,
  label,
  className,
}: {
  value: number
  max: number
  label?: string
  className?: string
}) {
  const ratio = max > 0 ? Math.min(value / max, 1) : 0
  const tint = ratio >= 0.9 ? 'var(--short)' : ratio >= 0.7 ? 'var(--warn)' : 'var(--accent)'

  return (
    <div className={cn('w-full', className)}>
      {label ? (
        <div className="text-fg-dim mb-1.5 flex items-center justify-between text-2xs">
          <span>{label}</span>
          <span className="tnum">{Math.round(ratio * 100)}%</span>
        </div>
      ) : null}
      <div
        className="bg-surface-3 h-1.5 w-full overflow-hidden rounded-full"
        role="meter"
        aria-valuenow={value}
        aria-valuemin={0}
        aria-valuemax={max}
      >
        <motion.div
          className="h-full rounded-full"
          style={{ background: tint }}
          initial={false}
          animate={{ width: `${ratio * 100}%` }}
          transition={prefersReducedMotion() ? { duration: 0 } : spring.standard}
        />
      </div>
    </div>
  )
}
