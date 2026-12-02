/**
 * Exposure against the portfolio cap, as an arc.
 *
 * A linear bar was here first and it was wrong for this number. A bar says "how
 * much of the way along", which is a progress idea -- and exposure is not
 * progress, it is a *level*. An arc is a gauge, and everyone already knows how
 * to read a gauge: the needle near the top is fine, the needle near the end is
 * not, and nobody has to be told which end is which.
 *
 * **It also has to survive being three accounts.** The cap
 * (`max_total_notional_usd`) is enforced across accounts, because three accounts
 * at one percent risk each is three percent of the portfolio on one signal --
 * which is exactly the trap this system exists to avoid. So the arc is
 * segmented: each account's share is drawn separately, and "which account is
 * using the room" is answerable without a second screen.
 *
 * The colour is earned rather than decorative: neutral while there is room,
 * amber past two thirds, red past ninety percent. Those are the only three
 * states worth distinguishing, and a continuous gradient would imply a precision
 * the number does not have.
 */

import { motion } from 'motion/react'
import { useId } from 'react'

import { cn } from '@/design/cn'
import { prefersReducedMotion, spring } from '@/design/motion'
import { useCopy } from '@/shared/i18n/useCopy'

export interface RiskSlice {
  label: string
  value: number
}

export interface RiskArcProps {
  slices: RiskSlice[]
  cap: number
  size?: number
  className?: string
}

/** 240 degrees with the gap at the bottom -- the classic gauge sweep.
 *
 * `polar` measures from straight up, so a sweep centred on up runs from -120 to
 * +120 and leaves its opening below. Getting this wrong once put the gap on the
 * right and the segments somewhere near the floor, which is how you learn to
 * write the convention down. */
const SWEEP = 240
const START = -120

function polar(cx: number, cy: number, radius: number, degrees: number) {
  const radians = ((degrees - 90) * Math.PI) / 180
  return { x: cx + radius * Math.cos(radians), y: cy + radius * Math.sin(radians) }
}

function arcPath(cx: number, cy: number, radius: number, from: number, to: number): string {
  const start = polar(cx, cy, radius, from)
  const end = polar(cx, cy, radius, to)
  const large = to - from > 180 ? 1 : 0
  return `M ${start.x} ${start.y} A ${radius} ${radius} 0 ${large} 1 ${end.x} ${end.y}`
}

export function RiskArc({ slices, cap, size = 132, className }: RiskArcProps) {
  const c = useCopy()
  const gapId = useId()
  const reduced = prefersReducedMotion()

  const used = slices.reduce((sum, slice) => sum + slice.value, 0)
  const ratio = cap > 0 ? Math.min(1, used / cap) : 0
  const radius = size / 2 - 10
  const centre = size / 2

  const tone = ratio >= 0.9 ? 'var(--short)' : ratio >= 0.66 ? 'var(--warn)' : 'var(--accent)'

  // Each account gets its own arc segment, laid end to end. A one-pixel gap
  // between them is what makes three accounts legible as three rather than as
  // one long arc.
  let cursor = 0
  const segments = slices
    .filter((slice) => slice.value > 0)
    .map((slice) => {
      const from = START + (cursor / cap) * SWEEP
      cursor += slice.value
      const to = START + (Math.min(cursor, cap) / cap) * SWEEP
      return { ...slice, from, to: Math.max(from + 0.5, to - 0.8) }
    })

  return (
    <div className={cn('relative', className)} style={{ width: size, height: size * 0.82 }}>
      <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} className="absolute inset-0">
        <title id={gapId}>{c.t('chart.capAria', { pct: c.n(Math.round(ratio * 100)) })}</title>

        {/* The empty track. Always the full sweep, so the remaining room is a
            visible quantity rather than an absence. */}
        <path
          d={arcPath(centre, centre, radius, START, START + SWEEP)}
          fill="none"
          stroke="var(--surface-3)"
          strokeWidth="9"
          strokeLinecap="round"
        />

        {segments.map((segment, index) => (
          <motion.path
            key={segment.label}
            d={arcPath(centre, centre, radius, segment.from, segment.to)}
            fill="none"
            stroke={tone}
            strokeWidth="9"
            strokeLinecap="round"
            opacity={1 - index * 0.22}
            initial={reduced ? false : { pathLength: 0 }}
            animate={{ pathLength: 1 }}
            transition={{ ...spring.gentle, delay: 0.06 * index }}
          />
        ))}

        {/* There was a red tick here marking the cap, drawn from radius-7 to
            radius+7 at the end of the sweep. It marked a place the track
            already marks -- the arc stops at the cap, that is what its end
            *is* -- and because it stuck out past the ring it read as a stray
            artefact beside the gauge rather than as part of it. The colour did
            the rest: red, at the one moment the number under it says 0%. */}
      </svg>

      {/* Centred on the arc's own middle, not on the box: the box is taller than
          the drawn shape because the sweep leaves a gap at the bottom, and
          bottom-aligning the label parks it in that gap. */}
      <div className="absolute inset-x-0 flex flex-col items-center" style={{ top: '38%' }}>
        <motion.span
          className="tnum text-lg leading-none font-semibold"
          style={{ color: tone }}
          initial={reduced ? false : { opacity: 0, y: 4 }}
          animate={{ opacity: 1, y: 0 }}
          transition={spring.gentle}
        >
          {Math.round(ratio * 100)}%
        </motion.span>
        <span className="text-fg-faint mt-1 text-2xs">{c.t('chart.ofCap')}</span>
      </div>
    </div>
  )
}
