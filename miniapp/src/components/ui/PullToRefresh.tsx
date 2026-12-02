/**
 * Pull to refresh, with the app's own mark drawing itself as you pull.
 *
 * The mark is a candlestick: a body and two wicks, the shape a trader reads
 * before they read anything. It draws in proportion to the pull, so the gesture
 * *is* the animation -- there is no separate reveal to watch, and letting go
 * early un-draws it.
 *
 * This one was cut from an earlier draft of the design rules for "answering none
 * of the three questions" and restored when the client said that rule was too
 * strict. It comes back under **character**: it plays only while a finger is
 * actively pulling, it cannot loop, and it delays nothing.
 *
 * **Only at the top, only downward.** A pull that starts mid-list is a scroll,
 * and hijacking it is the fastest way to make a list feel possessed.
 */

import { motion, useMotionValue, useTransform } from 'motion/react'
import { useCallback, useRef, useState, type ReactNode } from 'react'

import { cn } from '@/design/cn'
import { haptic } from '@/design/haptics'
import { prefersReducedMotion, spring } from '@/design/motion'

const THRESHOLD = 72
const MAX_PULL = 120

export interface PullToRefreshProps {
  onRefresh: () => Promise<void> | void
  children: ReactNode
  className?: string
}

export function PullToRefresh({ onRefresh, children, className }: PullToRefreshProps) {
  const pull = useMotionValue(0)
  const scroller = useRef<HTMLDivElement>(null)
  const startY = useRef<number | null>(null)
  const armed = useRef(false)
  const [busy, setBusy] = useState(false)

  const draw = useTransform(pull, [0, THRESHOLD], [0, 1])
  const spin = useTransform(pull, [THRESHOLD, MAX_PULL], [0, 180])
  const fade = useTransform(pull, [8, THRESHOLD * 0.7], [0, 1])
  // Up here with the others, not inline in the JSX below.
  //
  // There is an early return for reduced motion between this line and where the
  // value is used, so calling it down there made the hook conditional: a render
  // with reduced motion on ran three transforms and a render with it off ran
  // four. React counts hooks by position, and the count changing between two
  // renders of the same component is "Rendered fewer hooks than expected" --
  // which unmounts the tree. `prefersReducedMotion()` reads the media query
  // live, so the flip needs nothing more than the owner changing the setting on
  // their phone while the app is open, and this component wraps every screen.
  const lift = useTransform(pull, (value) => value * 0.4)

  const onPointerDown = useCallback((event: React.PointerEvent) => {
    // Only when already at the top. Anywhere else this is a scroll.
    if ((scroller.current?.scrollTop ?? 0) > 0) return
    startY.current = event.clientY
    armed.current = false
  }, [])

  const onPointerMove = useCallback(
    (event: React.PointerEvent) => {
      if (startY.current === null || busy) return
      const delta = event.clientY - startY.current
      if (delta <= 0) {
        pull.set(0)
        return
      }
      // Square-root resistance: the first pixels move freely and the last ones
      // fight back, which is what makes the threshold findable by feel.
      const resisted = Math.min(MAX_PULL, Math.sqrt(delta) * 8)
      pull.set(resisted)

      if (!armed.current && resisted >= THRESHOLD) {
        armed.current = true
        haptic.threshold()
      } else if (armed.current && resisted < THRESHOLD) {
        armed.current = false
      }
    },
    [busy, pull],
  )

  const onPointerUp = useCallback(async () => {
    const shouldRefresh = armed.current
    startY.current = null
    armed.current = false

    if (!shouldRefresh) {
      pull.set(0)
      return
    }

    setBusy(true)
    pull.set(THRESHOLD)
    try {
      await onRefresh()
    } finally {
      setBusy(false)
      pull.set(0)
    }
  }, [onRefresh, pull])

  if (prefersReducedMotion()) {
    return (
      <div ref={scroller} className={cn('h-full overflow-y-auto', className)}>
        {children}
      </div>
    )
  }

  return (
    <div className="relative h-full">
      <motion.div
        className="pointer-events-none absolute inset-x-0 top-0 flex justify-center pt-4"
        style={{ opacity: fade, y: lift }}
        aria-hidden
      >
        <motion.svg width="28" height="28" viewBox="0 0 24 24" style={{ rotate: spin }}>
          {/* A candlestick: the shape a trader reads before they read a word. */}
          <motion.path
            d="M12 3v4"
            stroke="var(--accent)"
            strokeWidth="2"
            strokeLinecap="round"
            style={{ pathLength: draw }}
          />
          <motion.rect
            x="8"
            y="7"
            width="8"
            height="10"
            rx="2"
            fill="none"
            stroke="var(--accent)"
            strokeWidth="2"
            style={{ pathLength: draw }}
          />
          <motion.path
            d="M12 17v4"
            stroke="var(--accent)"
            strokeWidth="2"
            strokeLinecap="round"
            style={{ pathLength: draw }}
          />
        </motion.svg>
      </motion.div>

      <motion.div
        ref={scroller}
        className={cn('h-full overflow-y-auto overscroll-contain', className)}
        style={{ y: pull }}
        transition={spring.standard}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerUp}
      >
        {children}
      </motion.div>
    </div>
  )
}
