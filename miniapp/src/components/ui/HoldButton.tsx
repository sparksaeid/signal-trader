/**
 * Press and hold, with a ring that fills.
 *
 * This is how the kill switch is engaged, and the shape of the control is the
 * safety argument. A tap is too easy to hit by accident on a phone in a pocket.
 * A confirmation dialog is worse: the moment the kill switch is needed is the
 * moment nobody wants to read a sentence and find a button. Holding is
 * deliberate, cannot happen by accident, and takes six hundred milliseconds --
 * which is faster than reading "are you sure?".
 *
 * It also mirrors the asymmetry already built into the bot and the script:
 * engaging is immediate, releasing asks. Stopping trading should never be the
 * harder direction.
 *
 * **Releasing early cancels and says so.** The ring runs backwards from wherever
 * it got to, rather than snapping to empty -- so a hold that was almost long
 * enough looks almost long enough, and the owner learns the duration by feel.
 *
 * **The hold is a clock, not an animation, and that distinction is the whole
 * safety property.** An earlier version measured the hold *with* the ring's
 * animation, and two holes followed. The ring was never reset after a
 * successful hold, so the next press animated from full to full, finished
 * immediately, and fired -- the button silently became a tap from its second
 * use onward. And under `prefers-reduced-motion` there was no animation to wait
 * for at all, so it fired on `pointerdown`: anyone with that setting had a
 * tap-to-stop button while the comment above it claimed otherwise.
 *
 * Now a timer decides when the hold is long enough and the ring only *reports*
 * it. Reduced motion changes what is drawn and never how long contact must
 * last.
 */

import { animate, motion, useMotionValue, useTransform } from 'motion/react'
import { useCallback, useEffect, useRef, useState } from 'react'

import { cn } from '@/design/cn'
import { haptic } from '@/design/haptics'
import { prefersReducedMotion, spring } from '@/design/motion'

const SIZE = 56
const STROKE = 3
const RADIUS = (SIZE - STROKE) / 2
const CIRCUMFERENCE = 2 * Math.PI * RADIUS

/** How long the finished ring stays full before emptying, so the fill is seen. */
const SETTLE_MS = 320

export interface HoldButtonProps {
  onComplete: () => void
  label: string
  /** Milliseconds of contact required. */
  duration?: number
  danger?: boolean
  disabled?: boolean
  children?: React.ReactNode
  className?: string
}

export function HoldButton({
  onComplete,
  label,
  duration = 600,
  danger = false,
  disabled = false,
  children,
  className,
}: HoldButtonProps) {
  const progress = useMotionValue(0)
  const dashOffset = useTransform(progress, (value) => CIRCUMFERENCE * (1 - value))
  const [holding, setHolding] = useState(false)
  const fired = useRef(false)
  const timer = useRef<number | null>(null)
  const settle = useRef<number | null>(null)

  const clearTimers = useCallback(() => {
    if (timer.current !== null) window.clearTimeout(timer.current)
    if (settle.current !== null) window.clearTimeout(settle.current)
    timer.current = null
    settle.current = null
  }, [])

  const cancel = useCallback(() => {
    setHolding(false)
    if (timer.current !== null) {
      window.clearTimeout(timer.current)
      timer.current = null
    }
    // Released before the clock ran out: run the ring backwards from wherever
    // it got to, so a hold that was nearly long enough looks nearly long enough.
    if (!fired.current) animate(progress, 0, { duration: 0.18, ease: [0.4, 0, 1, 1] })
  }, [progress])

  const start = useCallback(() => {
    if (disabled) return
    clearTimers()
    fired.current = false
    setHolding(true)
    haptic.press()

    // Always from empty. Without this the ring is still full from the previous
    // successful hold, and every press after the first is a tap.
    progress.set(0)
    if (!prefersReducedMotion()) {
      animate(progress, 1, { duration: duration / 1000, ease: 'linear' })
    }

    // The clock, not the animation, decides. Reduced motion changes what is
    // drawn; it never shortens how long contact must last.
    timer.current = window.setTimeout(() => {
      timer.current = null
      fired.current = true
      progress.set(1)
      haptic.confirm()
      onComplete()
      // Hold the full ring long enough to be seen, then empty it -- so the
      // control looks ready for the next press rather than permanently done.
      settle.current = window.setTimeout(() => {
        settle.current = null
        animate(progress, 0, { duration: 0.24, ease: [0.4, 0, 1, 1] })
      }, SETTLE_MS)
    }, duration)
  }, [clearTimers, disabled, duration, onComplete, progress])

  useEffect(() => {
    // A pointer released outside the element never fires pointerup on it, and
    // the ring would sit full forever. The window is the only reliable witness.
    if (!holding) return
    const stop = () => cancel()
    window.addEventListener('pointerup', stop)
    window.addEventListener('pointercancel', stop)
    return () => {
      window.removeEventListener('pointerup', stop)
      window.removeEventListener('pointercancel', stop)
    }
  }, [holding, cancel])

  // A press interrupted by an unmount must not fire afterwards.
  useEffect(() => clearTimers, [clearTimers])

  const tint = danger ? 'var(--short)' : 'var(--accent)'

  return (
    <button
      type="button"
      aria-label={label}
      aria-disabled={disabled || undefined}
      onPointerDown={start}
      onPointerUp={cancel}
      onPointerLeave={cancel}
      className={cn(
        'relative inline-flex flex-col items-center gap-2 select-none',
        disabled && 'opacity-45',
        className,
      )}
    >
      <span
        className="relative inline-grid place-items-center"
        style={{ width: SIZE, height: SIZE }}
      >
        <svg width={SIZE} height={SIZE} viewBox={`0 0 ${SIZE} ${SIZE}`} aria-hidden>
          <circle
            cx={SIZE / 2}
            cy={SIZE / 2}
            r={RADIUS}
            fill="none"
            stroke="var(--line-strong)"
            strokeWidth={STROKE}
          />
          <motion.circle
            cx={SIZE / 2}
            cy={SIZE / 2}
            r={RADIUS}
            fill="none"
            stroke={tint}
            strokeWidth={STROKE}
            strokeLinecap="round"
            strokeDasharray={CIRCUMFERENCE}
            style={{ strokeDashoffset: dashOffset }}
            // From the top, clockwise. A ring that starts at three o'clock reads
            // as decoration; one that starts at twelve reads as a timer.
            transform={`rotate(-90 ${SIZE / 2} ${SIZE / 2})`}
          />
        </svg>
        <motion.span
          className="absolute inset-0 grid place-items-center"
          animate={{ scale: holding ? 0.92 : 1 }}
          transition={spring.snappy}
          style={{ color: tint }}
        >
          {children}
        </motion.span>
      </span>
      <span className="text-2xs text-fg-dim">{label}</span>
    </button>
  )
}
