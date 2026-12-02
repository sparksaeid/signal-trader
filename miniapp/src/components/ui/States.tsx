/**
 * Empty and error states -- the two screens most apps forget.
 *
 * An empty list is the *first* thing a new owner sees, on every tab, before any
 * data exists. Shipping a blank rectangle there means the app's first impression
 * is that it is broken. So an empty state here explains what will fill it and
 * offers the action that starts.
 *
 * **The Channels empty state is a drawn diagram**, because the clearest
 * explanation of what this whole system does happens to be three words and two
 * arrows: کانال ← سیگنال ← معامله. It draws itself once on entry and then holds.
 * It is a diagram, not a loop.
 *
 * An error state is not an empty state wearing red. It says what failed, offers
 * a retry that does not lose the scroll position, and shows the correlation id,
 * because "it broke" plus an id is a complete bug report and "it broke" is not.
 */

import { motion } from 'motion/react'
import type { ReactNode } from 'react'

import { Button } from '@/components/ui/Button'
import { cn } from '@/design/cn'
import { prefersReducedMotion, spring } from '@/design/motion'
import { useCopy } from '@/shared/i18n/useCopy'

export function EmptyState({
  title,
  body,
  action,
  art,
  className,
}: {
  title: string
  body?: string
  action?: { label: string; onPress: () => void }
  art?: ReactNode
  className?: string
}) {
  return (
    <motion.div
      initial={{ opacity: 0, y: 8 }}
      animate={{ opacity: 1, y: 0 }}
      transition={spring.gentle}
      className={cn('flex flex-col items-center px-6 py-12 text-center', className)}
    >
      {art ? <div className="mb-5">{art}</div> : null}
      <h3 className="text-base font-medium">{title}</h3>
      {body ? <p className="text-fg-dim mt-2 max-w-xs text-sm leading-relaxed">{body}</p> : null}
      {action ? (
        <Button variant="primary" size="sm" className="mt-5" onClick={action.onPress}>
          {action.label}
        </Button>
      ) : null}
    </motion.div>
  )
}

export function ErrorState({
  // No default in the signature: the fallback is a translation, and a default
  // parameter cannot call a hook.
  title,
  body,
  correlationId,
  onRetry,
  className,
}: {
  title?: string
  body?: string
  /** The id from the error envelope. One grep away from the log line. */
  correlationId?: string
  onRetry?: () => void
  className?: string
}) {
  const c = useCopy()
  return (
    <div className={cn('flex flex-col items-center px-6 py-12 text-center', className)}>
      <span className="bg-short-wash text-short mb-4 grid size-12 place-items-center rounded-full">
        <svg viewBox="0 0 24 24" className="size-6" fill="none" stroke="currentColor">
          <path d="M12 8v5" strokeWidth="2" strokeLinecap="round" />
          <circle cx="12" cy="16.5" r="1.1" fill="currentColor" stroke="none" />
          <circle cx="12" cy="12" r="9" strokeWidth="1.6" />
        </svg>
      </span>
      <h3 className="text-base font-medium">{title ?? c.t('states.errorTitle')}</h3>
      {body ? <p className="text-fg-dim mt-2 max-w-xs text-sm leading-relaxed">{body}</p> : null}
      {onRetry ? (
        <Button size="sm" className="mt-5" onClick={onRetry}>
          {c.t('common.retry')}
        </Button>
      ) : null}
      {correlationId ? (
        <code className="text-fg-faint tnum mt-4 text-2xs">{correlationId}</code>
      ) : null}
    </div>
  )
}

/**
 * The one drawn empty state: what this system actually does, in one picture.
 *
 * Channel to signal to trade. It is the answer to "why is this list empty" and
 * to "what is this app for", which are the same question on day one.
 */
export function FlowArt() {
  const c = useCopy()
  const reduced = prefersReducedMotion()
  const nodes = [c.t('states.flow.channel'), c.t('states.flow.signal'), c.t('states.flow.trade')]

  return (
    <svg width="230" height="64" viewBox="0 0 230 64" aria-hidden className="overflow-visible">
      {nodes.map((label, index) => {
        const x = 12 + index * 78
        return (
          <g key={label}>
            <motion.rect
              x={x}
              y={16}
              width={62}
              height={32}
              rx={10}
              fill="var(--surface-2)"
              stroke="var(--line-strong)"
              // `y` here is a *transform*, not the SVG `y` attribute two lines
              // above it. Animating to 16 to "match" y={16} left every box
              // permanently translated 16px down from where it was drawn: the
              // label sat against the box's top edge and the arrows met it at
              // its corner. The rest position is 0, and the rise is the
              // animation.
              initial={reduced ? false : { opacity: 0, y: 6 }}
              animate={{ opacity: 1, y: 0 }}
              transition={{ ...spring.standard, delay: index * 0.09 }}
            />
            <motion.text
              x={x + 31}
              y={36}
              textAnchor="middle"
              fontSize="11"
              fill="var(--fg-dim)"
              initial={reduced ? false : { opacity: 0 }}
              animate={{ opacity: 1 }}
              transition={{ delay: 0.15 + index * 0.09 }}
            >
              {label}
            </motion.text>

            {index < nodes.length - 1 && (
              <motion.path
                d={`M${x + 66} 32 L${x + 74} 32`}
                stroke="var(--accent)"
                strokeWidth="1.8"
                strokeLinecap="round"
                initial={reduced ? false : { pathLength: 0 }}
                animate={{ pathLength: 1 }}
                transition={{ delay: 0.3 + index * 0.09, duration: 0.3 }}
              />
            )}
          </g>
        )
      })}
    </svg>
  )
}
