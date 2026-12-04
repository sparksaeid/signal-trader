/**
 * The surfaces: screens, sections, cards and rows.
 *
 * Elevation is **colour in dark and one shadow in light**. A drop shadow on a
 * near-black surface is invisible, and faking it with a lighter blur is what
 * makes most dark themes look muddy -- so dark stacks `--surface-1` to
 * `--surface-3` and light uses `--shadow`.
 *
 * No surface is ever tinted. A card that carries a colour is a card competing
 * with the only colour semantics this app has, which are profit and loss.
 */

import { motion } from 'motion/react'
import { useCallback, type ReactNode, type UIEvent } from 'react'

import { useLive } from '@/app/live'
import { cn } from '@/design/cn'
import { PRESS_SCALE, PRESS_SCALE_WIDE, spring, stagger } from '@/design/motion'

export function Screen({ children, className }: { children: ReactNode; className?: string }) {
  const setScrolled = useLive((state) => state.setScrolled)
  const onScroll = useCallback(
    (event: UIEvent<HTMLDivElement>) => setScrolled(event.currentTarget.scrollTop > 4),
    [setScrolled],
  )

  return (
    <div
      onScroll={onScroll}
      className={cn('h-full overflow-y-auto overscroll-contain', className)}
      // Content must clear both pieces of floating chrome -- the header above and
      // the nav below -- neither of which is in the flow. Written once here
      // rather than remembered on every screen, which is how the trades tab
      // ended up with its segmented control hidden behind the header.
      style={{
        paddingTop: 'calc(var(--safe-top) + var(--header-height) + var(--space-4))',
        paddingBottom: 'calc(var(--nav-height) + var(--safe-bottom) + var(--space-9))',
      }}
    >
      {children}
    </div>
  )
}

export function Section({
  id,
  title,
  action,
  children,
  className,
}: {
  id?: string
  title?: string
  action?: ReactNode
  children: ReactNode
  className?: string
}) {
  return (
    <section
      id={id}
      className={cn('px-4 pb-6', className)}
      style={{ scrollMarginTop: 'calc(var(--safe-top) + var(--header-height) + 12px)' }}
    >
      {(title || action) && (
        <header className="mb-3 flex items-center justify-between gap-3 px-1">
          {title ? (
            <h2 className="text-fg-dim text-xs font-medium tracking-wide">{title}</h2>
          ) : (
            <span />
          )}
          {action}
        </header>
      )}
      {children}
    </section>
  )
}

export interface CardProps {
  children: ReactNode
  className?: string
  onClick?: () => void
  /** Position in a list, for the entrance stagger. */
  index?: number
  /** Raised one step. For a sheet, or for the one card that is the answer. */
  lifted?: boolean
}

export function Card({ children, className, onClick, index, lifted = false }: CardProps) {
  const interactive = Boolean(onClick)
  return (
    <motion.div
      // Present only when the card is part of an entering list; a card that
      // re-renders in place must not re-animate.
      initial={index === undefined ? false : { opacity: 0, y: 8 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ ...spring.standard, delay: index === undefined ? 0 : stagger(index) }}
      whileTap={interactive ? { scale: PRESS_SCALE, transition: { duration: 0 } } : undefined}
      onClick={onClick}
      role={interactive ? 'button' : undefined}
      tabIndex={interactive ? 0 : undefined}
      className={cn(
        'bg-surface border-line rounded-lg border',
        lifted ? 'shadow-[var(--shadow-lifted)] dark:bg-surface-2' : 'shadow-[var(--shadow)]',
        interactive && 'cursor-pointer',
        className,
      )}
    >
      {children}
    </motion.div>
  )
}

/**
 * A label on one side and a value on the other, which is most of a settings
 * screen.
 *
 * `stack` puts the value on its own line underneath. Use it when the value is a
 * *group of controls* rather than a reading: a row of chips beside a label
 * leaves the label eighty pixels to live in, and the hint underneath it then
 * wraps to four lines to say one sentence. Which side that line starts on is
 * left to the writing direction -- these are the rows the two languages disagree
 * about most, so nothing here is pinned to left or right.
 */
export function Row({
  label,
  value,
  hint,
  onClick,
  stack = false,
  className,
}: {
  label: ReactNode
  value?: ReactNode
  hint?: ReactNode
  onClick?: () => void
  stack?: boolean
  className?: string
}) {
  const interactive = Boolean(onClick)
  return (
    <motion.div
      whileTap={interactive ? { scale: PRESS_SCALE_WIDE, transition: { duration: 0 } } : undefined}
      transition={spring.snappy}
      onClick={onClick}
      role={interactive ? 'button' : undefined}
      tabIndex={interactive ? 0 : undefined}
      className={cn(
        'border-line flex min-h-14 gap-4 border-b px-4 py-3 last:border-b-0',
        stack ? 'flex-col items-stretch gap-2.5' : 'items-center justify-between',
        interactive && 'cursor-pointer',
        className,
      )}
    >
      {/* `flex-1`, not merely `min-w-0`. Without it the column sizes to its
          content and shrinks only once it collides -- so English hints clipped
          at their natural width while eighty pixels of the row sat empty beside
          them. The label still truncates, because a label is a name and a
          second line of one reads as a mistake; the hint wraps, because a hint
          is a sentence and half a sentence is worse than two lines of one. */}
      <div className="min-w-0 flex-1">
        <div className="truncate text-base">{label}</div>
        {hint ? (
          <div className="text-fg-faint mt-0.5 text-xs leading-snug text-balance">{hint}</div>
        ) : null}
      </div>
      {value ? (
        <div className={cn('text-fg-dim text-base', stack ? 'min-w-0' : 'shrink-0')}>{value}</div>
      ) : null}
    </motion.div>
  )
}

/** A hairline between rows that are not inside a Card. */
export function Divider({ className }: { className?: string }) {
  return <div className={cn('bg-line h-px w-full', className)} />
}
