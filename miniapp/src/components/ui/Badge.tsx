/**
 * Badges, chips and dots -- the small labels that carry status.
 *
 * Every one of them says a word as well as showing a colour. A health dot alone
 * is unreadable to a colour-blind owner, unreadable in a black-and-white
 * screenshot, and invisible to a screen reader; the word is what makes the
 * colour an emphasis rather than the message.
 */

import { motion } from 'motion/react'
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'

import { cn } from '@/design/cn'
import { haptic } from '@/design/haptics'
import { PRESS_SCALE, spring } from '@/design/motion'

export type Tone = 'neutral' | 'accent' | 'long' | 'short' | 'warn'

const TONES: Record<Tone, string> = {
  neutral: 'bg-surface-2 text-fg-dim border-line',
  accent: 'bg-accent-wash text-accent border-accent/20',
  long: 'bg-long-wash text-long border-long/20',
  short: 'bg-short-wash text-short border-short/20',
  warn: 'bg-warn/12 text-warn border-warn/20',
}

export function Badge({
  children,
  tone = 'neutral',
  className,
}: {
  children: ReactNode
  tone?: Tone
  className?: string
}) {
  return (
    <span
      className={cn(
        'inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-2xs font-medium',
        TONES[tone],
        className,
      )}
    >
      {children}
    </span>
  )
}

/** A status light with its word beside it. Never the light alone. */
export function Dot({
  tone = 'neutral',
  label,
  className,
}: {
  tone?: Tone
  label?: string
  className?: string
}) {
  const fill = {
    neutral: 'bg-fg-faint',
    accent: 'bg-accent',
    long: 'bg-long',
    short: 'bg-short',
    warn: 'bg-warn',
  }[tone]

  return (
    <span className={cn('inline-flex items-center gap-1.5', className)}>
      <span className={cn('size-2 shrink-0 rounded-full', fill)} aria-hidden />
      {label ? <span className="text-fg-dim text-xs">{label}</span> : null}
    </span>
  )
}

/** A tappable chip -- a filter, or a quick action under a hero. */
export function Chip({
  children,
  selected = false,
  onClick,
  className,
}: {
  children: ReactNode
  selected?: boolean
  onClick?: () => void
  className?: string
}) {
  return (
    <motion.button
      type="button"
      aria-pressed={selected}
      onClick={() => {
        haptic.select()
        onClick?.()
      }}
      whileTap={{ scale: PRESS_SCALE, transition: { duration: 0 } }}
      transition={spring.snappy}
      className={cn(
        'inline-flex h-9 shrink-0 items-center gap-1.5 rounded-full border px-3.5 text-sm',
        // Never wrap: this is a fixed-height pill, and a second line inside h-9
        // is clipped, not wrapped -- which is how a sort label lost its first word.
        'whitespace-nowrap',
        'transition-colors duration-150',
        selected
          ? 'bg-accent-wash text-accent border-accent/25'
          : 'bg-surface-2 text-fg-dim border-line',
        className,
      )}
    >
      {children}
    </motion.button>
  )
}

/**
 * A set of chips where the choice *slides* rather than jumping.
 *
 * Two chips changing colour at once is a state change; one highlight travelling
 * between them is a movement, and movement is what tells the eye that the thing
 * it was looking at is the same thing it is looking at now. Theme and language
 * are the two switches whose effect is the loudest -- every colour in the app,
 * or every word and the direction they run in -- so they are the two that most
 * need something continuous underneath the discontinuity.
 *
 * The highlight is anchored at `left-0` and moved by a measured `translateX`,
 * the same physical pairing the segmented control arrived at after `start-0`
 * resolved to the far edge under Persian and put the indicator off the track.
 * The travel is a CSS transition for the same reason it is there: three
 * components in this app have had Motion's `animate` fail to write a transform,
 * and a slide between two known points is not what a gesture library is for.
 */
export function ChipGroup<T extends string>({
  options,
  value,
  onChange,
  className,
}: {
  options: readonly { value: T; label: ReactNode }[]
  value: T
  onChange: (value: T) => void
  className?: string
}) {
  const trackRef = useRef<HTMLDivElement>(null)
  const chips = useRef<Record<string, HTMLButtonElement | null>>({})
  const [pill, setPill] = useState<{ x: number; w: number } | null>(null)

  const measure = useCallback(() => {
    const active = chips.current[value]
    if (!active) return
    setPill({ x: active.offsetLeft, w: active.offsetWidth })
  }, [value])

  // Layout effect, so the highlight is never painted at the previous choice's
  // place for one frame -- which reads as a flicker, not as a transition.
  useLayoutEffect(measure, [measure, options])

  useEffect(() => {
    const track = trackRef.current
    if (!track || typeof ResizeObserver === 'undefined') return
    // The track *and* the chips: switching language rewrites every label, and
    // the container can keep its width while the chips inside it all change.
    const observer = new ResizeObserver(measure)
    observer.observe(track)
    for (const chip of Object.values(chips.current)) if (chip) observer.observe(chip)
    return () => observer.disconnect()
  }, [measure, options])

  return (
    <div ref={trackRef} role="radiogroup" className={cn('relative flex gap-1.5', className)}>
      {pill && (
        <span
          aria-hidden
          className={cn(
            'bg-accent-wash border-accent/25 absolute inset-y-0 left-0 rounded-full border',
            'motion-safe:transition-[transform,width] motion-safe:duration-300',
            'motion-safe:ease-[var(--ease-out)]',
          )}
          style={{ transform: `translateX(${pill.x}px)`, width: pill.w }}
        />
      )}

      {options.map((option) => {
        const selected = option.value === value
        return (
          <motion.button
            key={option.value}
            ref={(element) => {
              chips.current[option.value] = element
            }}
            type="button"
            role="radio"
            aria-checked={selected}
            onClick={() => {
              if (selected) return
              haptic.select()
              onChange(option.value)
            }}
            whileTap={{ scale: PRESS_SCALE, transition: { duration: 0 } }}
            transition={spring.snappy}
            className={cn(
              'relative z-10 inline-flex h-9 shrink-0 items-center rounded-full px-3.5 text-sm',
              'whitespace-nowrap transition-colors duration-200',
              selected ? 'text-accent' : 'text-fg-dim',
            )}
          >
            {option.label}
          </motion.button>
        )
      })}
    </div>
  )
}
