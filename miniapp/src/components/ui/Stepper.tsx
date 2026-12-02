/**
 * A number you can set exactly, including the ones with a wide range.
 *
 * The gates panel listed eleven rules and let the owner change none of them --
 * the same defect the target shares had, and a worse one here, because these are
 * the numbers that decide how much money a signal is allowed to move. The client
 * cannot use scripts; a setting that exists only as a row of text is a setting
 * they do not have.
 *
 * **Why a stepper and not a slider.** A slider is for a value you want to *feel*
 * against its range -- the share of a position, where 40 next to 35 next to 25 is
 * a shape. These are not that. "Risk one percent per trade" and "cap the book at
 * a thousand dollars" are decisions with exact answers, and a slider makes the
 * exact answer the hardest thing to hit.
 *
 * **Hold to repeat, and it accelerates.** A cap that runs to 100,000 in steps of
 * 100 is a thousand taps. The first few repeats are slow enough to stop on the
 * number you wanted, and it speeds up while you keep holding, so coarse travel
 * and fine landing are the same gesture. Every step gives a detent tick, which
 * is what makes it possible to stop without watching the digits.
 *
 * Bounds are enforced at the edge rather than after the fact: at the maximum the
 * plus is dead and says so by looking dead. Nothing here can produce a value the
 * risk engine would reject.
 */

import { motion } from 'motion/react'
import { useCallback, useEffect, useRef, useState } from 'react'

import { cn } from '@/design/cn'
import { haptic } from '@/design/haptics'
import { respectMotion, spring } from '@/design/motion'

/** Before a hold starts repeating -- long enough that a tap is only ever one step. */
const HOLD_DELAY_MS = 420
/** The first repeat interval, and the floor it accelerates down to. */
const REPEAT_START_MS = 180
const REPEAT_FLOOR_MS = 40

export interface StepperProps {
  value: number
  onChange: (value: number) => void
  min: number
  max: number
  step: number
  /** How the number reads. Units and digits belong to the language, not here. */
  format: (value: number) => string
  labels: { decrease: string; increase: string }
  className?: string
}

export function Stepper({
  value,
  onChange,
  min,
  max,
  step,
  format,
  labels,
  className,
}: StepperProps) {
  const timers = useRef<number[]>([])
  const [held, setHeld] = useState<-1 | 0 | 1>(0)

  const clear = useCallback(() => {
    for (const id of timers.current) window.clearTimeout(id)
    timers.current = []
    setHeld(0)
  }, [])

  // A held button whose component unmounts would otherwise keep firing.
  useEffect(() => clear, [clear])

  // Read through a ref at fire time rather than closing over `value`: the
  // repeat chain outlives the render that started it, and a stale closure would
  // step from the same number forever.
  const latest = useRef(value)
  latest.current = value

  const nudge = useCallback(
    (direction: -1 | 1) => {
      const next = Math.min(
        max,
        Math.max(min, Math.round((latest.current + direction * step) / step) * step),
      )
      if (next === latest.current) {
        clear()
        return false
      }
      haptic.detent()
      onChange(next)
      return true
    },
    [clear, max, min, onChange, step],
  )

  const start = useCallback(
    (direction: -1 | 1) => {
      clear()
      setHeld(direction)
      if (!nudge(direction)) return

      const repeat = (delay: number) => {
        const id = window.setTimeout(() => {
          if (!nudge(direction)) return
          // Accelerate toward the floor: coarse travel and a fine landing out
          // of one gesture.
          repeat(Math.max(REPEAT_FLOOR_MS, delay * 0.82))
        }, delay)
        timers.current.push(id)
      }

      const first = window.setTimeout(() => repeat(REPEAT_START_MS), HOLD_DELAY_MS)
      timers.current.push(first)
    },
    [clear, nudge],
  )

  const atMin = value <= min
  const atMax = value >= max

  const button = (direction: -1 | 1, disabled: boolean, label: string, path: string) => (
    <motion.button
      type="button"
      aria-label={label}
      disabled={disabled}
      onPointerDown={(event) => {
        if (disabled) return
        // Capture, so a finger that slides off the button still ends the hold
        // on release instead of repeating until something else interrupts it.
        // Optional because it is genuinely absent in places this runs -- jsdom
        // has no pointer capture, and neither do the oldest WebViews. Losing it
        // costs the slide-off case; losing the whole handler to a TypeError
        // costs the button.
        event.currentTarget.setPointerCapture?.(event.pointerId)
        start(direction)
      }}
      onPointerUp={clear}
      onPointerCancel={clear}
      onPointerLeave={clear}
      whileTap={disabled ? undefined : { scale: 0.9, transition: { duration: 0 } }}
      animate={{ scale: held === direction && !disabled ? 0.92 : 1 }}
      transition={respectMotion(spring.snappy)}
      className={cn(
        'grid size-9 shrink-0 touch-none place-items-center rounded-full transition-colors duration-150',
        disabled ? 'bg-surface-3 text-fg-faint/35' : 'bg-surface-3 text-fg active:bg-accent-wash',
      )}
    >
      <svg viewBox="0 0 24 24" className="size-4" fill="none" stroke="currentColor" aria-hidden>
        <path d={path} strokeWidth="2.2" strokeLinecap="round" />
      </svg>
    </motion.button>
  )

  return (
    // LTR: minus on the left and plus on the right in both languages. This is a
    // number line, not a sentence -- the same reason the charts do not mirror.
    <div dir="ltr" className={cn('flex items-center gap-2', className)}>
      {button(-1, atMin, labels.decrease, 'M6 12h12')}
      <span className="tnum min-w-[5.5rem] text-center text-sm font-medium">{format(value)}</span>
      {button(1, atMax, labels.increase, 'M12 6v12M6 12h12')}
    </div>
  )
}
