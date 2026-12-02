/**
 * Waiting, without a spinner and without a shimmer.
 *
 * **No spinner, anywhere in this app.** A spinner says the app does not know
 * what it is about to show. A skeleton says it does, and reserves the exact
 * space, so nothing on the screen moves when the data lands. Zero layout shift
 * is a measurable property, not a preference.
 *
 * **And no shimmer.** A sweeping gradient is a loop, and loops are the one
 * absolute in the motion law -- something that repeats forever stops being
 * character and becomes wallpaper. What is here instead is a single slow breath
 * of opacity: enough to say "still working", too little to watch.
 *
 * The skeleton is also the thing the real content *becomes*: `SkeletonSwap`
 * shares a layout id, so the block morphs into the card rather than cross-fading
 * with it. A cross-fade between two different shapes is what a template does.
 */

import { AnimatePresence, motion } from 'motion/react'
import type { ReactNode } from 'react'

import { cn } from '@/design/cn'
import { fade, prefersReducedMotion, spring } from '@/design/motion'

export interface SkeletonProps {
  className?: string
  /** Exact final height, so the layout does not move when content arrives. */
  height?: number | string
  width?: number | string
  rounded?: 'sm' | 'md' | 'lg' | 'full'
}

const ROUNDING = {
  sm: 'rounded-sm',
  md: 'rounded-md',
  lg: 'rounded-lg',
  full: 'rounded-full',
} as const

export function Skeleton({ className, height, width, rounded = 'md' }: SkeletonProps) {
  return (
    <motion.div
      aria-hidden
      className={cn('bg-surface-2', ROUNDING[rounded], className)}
      style={{ height, width }}
      animate={prefersReducedMotion() ? undefined : { opacity: [0.55, 0.85, 0.55] }}
      transition={{ duration: 1.8, repeat: Infinity, ease: 'easeInOut' }}
    />
  )
}

/** A skeleton shaped like the card it is standing in for. */
export function SkeletonCard({ lines = 3 }: { lines?: number }) {
  return (
    <div className="bg-surface border-line rounded-lg border p-4">
      <div className="mb-3 flex items-center justify-between">
        <Skeleton height={16} width={96} />
        <Skeleton height={16} width={56} />
      </div>
      <div className="space-y-2">
        {Array.from({ length: lines }, (_, index) => (
          <Skeleton key={index} height={12} width={index === lines - 1 ? '60%' : '100%'} />
        ))}
      </div>
    </div>
  )
}

/**
 * The morph: one element that is a skeleton and then is the content.
 *
 * `layoutId` is what makes it a morph rather than a swap -- the same element
 * persists across the change and its box animates. This is the fourth named
 * micro-interaction, and it is continuity: the card came from *there*.
 */
export function SkeletonSwap({
  loading,
  id,
  skeleton,
  children,
}: {
  loading: boolean
  /** Unique per swap. Two swaps sharing an id will animate into each other. */
  id: string
  skeleton: ReactNode
  children: ReactNode
}) {
  return (
    <AnimatePresence mode="popLayout" initial={false}>
      {loading ? (
        <motion.div
          key={`${id}-skeleton`}
          layoutId={id}
          exit={{ opacity: 0, transition: fade.leave }}
        >
          {skeleton}
        </motion.div>
      ) : (
        <motion.div
          key={`${id}-content`}
          layoutId={id}
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          transition={spring.standard}
        >
          {children}
        </motion.div>
      )}
    </AnimatePresence>
  )
}
