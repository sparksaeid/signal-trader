/**
 * A segmented control whose selection slides.
 *
 * One element that moves between options rather than several that cross-fade:
 * one moving object is easier for the eye to follow, and it answers "where did
 * the selection come from".
 *
 * Its position is **measured** from the active button rather than computed from
 * a percentage, which is what lets options of different widths -- "باز" against
 * "در انتظار" -- line up exactly.
 *
 * **Two bugs lived here, and both are worth keeping written down.**
 *
 * The first: the indicator was anchored with `start-0`, a *logical* inset that
 * resolves to `right: 0` under RTL, and then translated by `offsetLeft`, which
 * is a *physical* offset from the left edge. Adding one to the other put the
 * indicator 230px past the right end of a 341px track -- entirely outside it. It
 * was not crooked, it was invisible, which is why it survived several rounds of
 * looking at screenshots. **Measure physically, anchor physically.**
 *
 * The second: with the anchor fixed, the indicator still never moved. The
 * measurement was never the problem -- a probe printed the resolved button and
 * its offset on every change (`7d | ۷ روز | 115`, `30d | ۳۰ روز | 4`), all
 * correct -- while the element's inline `transform` stayed at its first value.
 * The animation library was being handed the right number and not writing it to
 * the DOM, through both a state-driven `animate` prop and a spring-driven
 * `MotionValue`.
 *
 * So the indicator does not use it. A `translateX` in the style attribute and a
 * CSS transition is the same movement with none of that surface: it cannot
 * desync from the state it renders, it needs no library on the critical path of
 * the most-tapped control in the app, and `motion-safe:` gives it the
 * reduced-motion behaviour for free. **Not every moving thing needs an animation
 * library, and the ones that break are the ones that did not need it.**
 */

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'

import { cn } from '@/design/cn'
import { haptic } from '@/design/haptics'
import { count } from '@/shared/format'

export interface SegmentOption<T extends string> {
  value: T
  label: string
  /** A count beside the label, for "Open (3)". */
  badge?: number
}

export interface SegmentProps<T extends string> {
  options: readonly SegmentOption<T>[]
  value: T
  onChange: (value: T) => void
  className?: string
}

export function Segment<T extends string>({
  options,
  value,
  onChange,
  className,
}: SegmentProps<T>) {
  const { i18n } = useTranslation()
  const trackRef = useRef<HTMLDivElement>(null)
  const buttons = useRef<Record<string, HTMLButtonElement | null>>({})
  const [pill, setPill] = useState<{ x: number; w: number } | null>(null)

  const measure = useCallback(() => {
    const active = buttons.current[value]
    if (!active) return
    // offsetLeft is physical, and so is the `left-0` anchor below. That pairing
    // is the whole fix for the RTL half of the bug in this file's docstring.
    setPill({ x: active.offsetLeft, w: active.offsetWidth })
  }, [value])

  // Layout effect, not effect: measuring after paint shows one frame in the
  // wrong place, and one frame is enough to look broken.
  useLayoutEffect(measure, [measure, options])

  useEffect(() => {
    const track = trackRef.current
    if (!track || typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(measure)
    observer.observe(track)
    // The buttons are observed too, not just the track. A full-width track keeps
    // its size while its options change theirs -- which is exactly what happens
    // when the webfont swaps in and every Persian label re-measures a few pixels
    // wider. Observing only the track leaves the indicator aligned to the
    // fallback font.
    for (const button of Object.values(buttons.current)) {
      if (button) observer.observe(button)
    }
    return () => observer.disconnect()
  }, [measure, options])

  return (
    <div
      ref={trackRef}
      role="tablist"
      className={cn(
        'bg-surface-2 border-line relative flex items-stretch rounded-md border p-1',
        className,
      )}
    >
      {pill && (
        <span
          aria-hidden
          className={cn(
            'bg-surface absolute inset-y-1 left-0 rounded-sm shadow-[var(--shadow)]',
            // 200ms, not 300. Three hundred milliseconds is comfortably inside
            // the range where a person stops reading a movement as *their*
            // movement and starts reading it as the app being slow -- which is
            // exactly the word the client used. The indicator answers a tap, and
            // an answer has to arrive while the tap is still in mind.
            'motion-safe:transition-[transform,width] motion-safe:duration-200',
            'motion-safe:ease-[var(--ease-out)]',
          )}
          style={{ transform: `translateX(${pill.x}px)`, width: pill.w }}
        />
      )}

      {options.map((option) => {
        const selected = option.value === value
        return (
          <button
            key={option.value}
            ref={(element) => {
              buttons.current[option.value] = element
            }}
            type="button"
            role="tab"
            aria-selected={selected}
            onClick={() => {
              if (selected) return
              haptic.select()
              onChange(option.value)
            }}
            className={cn(
              'relative z-10 flex flex-1 items-center justify-center gap-1.5 rounded-sm',
              'px-3 py-2 text-sm font-medium transition-colors duration-150',
              selected ? 'text-fg' : 'text-fg-dim',
            )}
          >
            {option.label}
            {option.badge !== undefined && option.badge > 0 ? (
              // A tally is prose, so it takes the language's digits -- unlike a
              // price, which stays Latin because it gets read against the
              // exchange and pasted into it. Hence no `tnum` here either: these
              // never need to align in a column.
              <span className="text-fg-faint text-2xs">
                {count(option.badge, i18n.language === 'en' ? 'en' : 'fa')}
              </span>
            ) : null}
          </button>
        )
      })}
    </div>
  )
}
