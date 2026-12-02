/**
 * A sparkline, hand-drawn.
 *
 * Not a charting library. This is forty lines of SVG that has to match the
 * design system exactly, sit inside a hero without a container, and draw itself
 * once on entry -- and reaching for a library to do that is how a dashboard
 * starts looking like every other dashboard.
 *
 * **It draws itself on first paint and never again.** `pathLength` from 0 to 1
 * over 900ms is character: it carries no information the static line does not.
 * It is allowed because it happens once per entry, cannot loop, and delays
 * nothing -- the value beside it is already readable. Under
 * `prefers-reduced-motion` the line is simply there.
 *
 * The area fill arrives *behind* the line afterwards, which is the order the eye
 * expects: the shape is defined, then it is filled.
 */

import { motion } from 'motion/react'
import { useId, useMemo } from 'react'

import { cn } from '@/design/cn'
import { prefersReducedMotion } from '@/design/motion'

export interface SparklineProps {
  /** Oldest first. Fewer than two points renders nothing rather than a dot. */
  points: number[]
  width?: number
  height?: number
  /** Overrides the sign-derived colour. */
  tone?: 'long' | 'short' | 'accent' | 'auto'
  className?: string
  /** Time runs left to right in every language. Charts never mirror. */
  strokeWidth?: number
}

export function Sparkline({
  points,
  width = 160,
  height = 44,
  tone = 'auto',
  strokeWidth = 2,
  className,
}: SparklineProps) {
  const gradientId = useId()

  const geometry = useMemo(() => {
    if (points.length < 2) return null

    const min = Math.min(...points)
    const max = Math.max(...points)
    // A flat series would divide by zero and then draw a line through the top;
    // centring it is the honest picture of "nothing changed".
    const span = max - min || 1
    const stepX = width / (points.length - 1)
    const pad = strokeWidth

    const coords = points.map((value, index) => {
      const x = index * stepX
      const y = pad + (1 - (value - min) / span) * (height - pad * 2)
      return [x, y] as const
    })

    const line = coords
      .map(([x, y], index) => `${index === 0 ? 'M' : 'L'}${x.toFixed(2)},${y.toFixed(2)}`)
      .join(' ')
    const area = `${line} L${width},${height} L0,${height} Z`

    return { line, area, rising: points[points.length - 1] >= points[0] }
  }, [points, width, height, strokeWidth])

  if (!geometry) return <div className={className} style={{ width, height }} />

  const stroke =
    tone === 'auto' ? (geometry.rising ? 'var(--long)' : 'var(--short)') : `var(--${tone})`

  const reduced = prefersReducedMotion()

  return (
    <svg
      viewBox={`0 0 ${width} ${height}`}
      width={width}
      height={height}
      className={cn('overflow-visible', className)}
      // No `dir` needed: SVG coordinates are absolute, so an RTL ancestor does
      // not mirror this. Which is the behaviour we want -- time runs left to
      // right in every language, because a trader's mental model of a chart is
      // not language-dependent.
      aria-hidden="true"
      preserveAspectRatio="none"
    >
      <defs>
        <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor={stroke} stopOpacity="0.22" />
          <stop offset="100%" stopColor={stroke} stopOpacity="0" />
        </linearGradient>
      </defs>

      <motion.path
        d={geometry.area}
        fill={`url(#${gradientId})`}
        initial={reduced ? false : { opacity: 0 }}
        animate={{ opacity: 1 }}
        transition={{ delay: 0.45, duration: 0.5 }}
      />
      <motion.path
        d={geometry.line}
        fill="none"
        stroke={stroke}
        strokeWidth={strokeWidth}
        strokeLinecap="round"
        strokeLinejoin="round"
        initial={reduced ? false : { pathLength: 0 }}
        animate={{ pathLength: 1 }}
        transition={{ duration: 0.9, ease: [0.32, 0.72, 0, 1] }}
      />
    </svg>
  )
}
