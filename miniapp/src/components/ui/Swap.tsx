/**
 * Content that changes because a control changed, and does not jump doing it.
 *
 * The segmented controls -- today / 7 days / 30 days, open / pending / closed --
 * animate their own indicator and then replace everything beneath them in a
 * single frame. The client's description of the result was exact: *"انگار که ربات
 * لگ داره"*. It is not lag. It is that the indicator moves and the content cuts,
 * so the two halves of one gesture disagree about whether anything is moving.
 *
 * `Swap` gives the content the other half. Keyed on whatever the control
 * selected, the outgoing copy fades and lifts a few pixels while the incoming
 * one settles in behind it -- a change of subject rather than a redraw.
 *
 * **`mode="popLayout"` matters here.** The default waits for the exit to finish
 * before the entrance begins, which doubles the duration and reads as a stall.
 * Popped out of layout, the two overlap and the whole exchange is under 200ms.
 *
 * Deliberately *not* for lists that filter or re-sort: those want `layout` on
 * their rows, so a row that survives the change travels to its new place instead
 * of dying and being reborn somewhere else. This is for panels that are wholly
 * replaced.
 */

import { AnimatePresence, motion } from 'motion/react'
import type { ReactNode } from 'react'

import { cn } from '@/design/cn'
import { prefersReducedMotion, spring } from '@/design/motion'

export function Swap({
  as: key,
  children,
  className,
  /** Distance the outgoing copy lifts. Small: this is a change, not a departure. */
  travel = 6,
}: {
  as: string | number
  children: ReactNode
  className?: string
  travel?: number
}) {
  const reduced = prefersReducedMotion()

  if (reduced) return <div className={className}>{children}</div>

  return (
    <AnimatePresence initial={false} mode="popLayout">
      <motion.div
        key={key}
        initial={{ opacity: 0, y: travel }}
        animate={{ opacity: 1, y: 0 }}
        exit={{ opacity: 0, y: -travel, transition: { duration: 0.12 } }}
        transition={spring.snappy}
        className={cn(className)}
      >
        {children}
      </motion.div>
    </AnimatePresence>
  )
}
