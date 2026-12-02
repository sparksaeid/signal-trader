/**
 * A thin header, and the one thing it is for.
 *
 * Not a title bar -- the tab bar already says where you are, and repeating it at
 * the top wastes the most valuable strip on a phone. What this carries is the
 * answer to a question that has no other home: **is this app currently connected
 * to the thing it is reporting on?**
 *
 * Without it, a websocket that dropped looks exactly like a market that went
 * quiet. Numbers stop moving and nothing says why, which is the worst failure a
 * live dashboard can have, because it fails toward looking fine.
 *
 * One dot, a word, and the time of the last update. It sits above the scroll
 * rather than inside it, so it is answerable at any scroll position, and it
 * blurs the content behind rather than hiding it.
 */

import { motion } from 'motion/react'
import { useEffect, useState } from 'react'

import { useLive, type Connection } from '@/app/live'
import { cn } from '@/design/cn'
import { prefersReducedMotion, spring } from '@/design/motion'
import { useCopy, type Copy } from '@/shared/i18n/useCopy'

const TONES: Record<Connection, string> = {
  live: 'bg-long',
  connecting: 'bg-warn',
  offline: 'bg-short',
}

function staleness(c: Copy, seconds: number): string {
  if (seconds < 12) return c.t('conn.justNow')
  // Rounded to five, because a figure that changes every second reads as
  // activity and this line is about the absence of it.
  if (seconds < 60) return c.tn('conn.secondsAgo', Math.floor(seconds / 5) * 5)
  if (seconds < 3600) return c.tn('conn.minutesAgo', Math.floor(seconds / 60))
  // Past an hour the exact figure stops mattering and the fact does not.
  return c.t('conn.overAnHour')
}

export function AppHeader() {
  const c = useCopy()
  const connection = useLive((state) => state.connection)
  const lastUpdate = useLive((state) => state.lastUpdate)
  const scrolled = useLive((state) => state.scrolled)
  const [seconds, setSeconds] = useState(0)
  const reduced = prefersReducedMotion()

  // One shared five-second timer for the whole app rather than one per row: a
  // feed of forty relative timestamps with forty timers is forty re-renders a
  // second for a word that changes once a minute.
  useEffect(() => {
    const tick = () => setSeconds(Math.floor((Date.now() - lastUpdate) / 1000))
    tick()
    const timer = setInterval(tick, 5000)
    return () => clearInterval(timer)
  }, [lastUpdate])

  return (
    <motion.header
      className={cn(
        'pointer-events-none absolute inset-x-0 top-0 border-b',
        // Saturation is the half of glass that gets forgotten: a blur on its own
        // desaturates what is behind it, so a green P&L scrolling under the
        // header would go grey exactly as it passed.
        'backdrop-blur-[var(--glass-blur)] backdrop-saturate-[var(--glass-saturate)]',
      )}
      style={{ zIndex: 'var(--z-sticky)', paddingTop: 'var(--safe-top)' }}
      // Over the top of a page the header is nothing but its dot; the moment
      // content slides under it, it earns a hairline and a blur.
      initial={false}
      animate={{
        borderBottomColor: scrolled ? 'var(--line)' : 'rgba(0,0,0,0)',
        backgroundColor: scrolled ? 'var(--glass-bg)' : 'rgba(0,0,0,0)',
        backdropFilter: scrolled ? 'blur(20px)' : 'blur(0px)',
      }}
      transition={{ duration: 0.22, ease: [0.32, 0.72, 0, 1] }}
    >
      <div
        className="flex items-center justify-between px-4"
        style={{ height: 'var(--header-height)' }}
      >
        <div className="flex items-center gap-2">
          <span className="relative flex size-2">
            {/* The one place a repeating animation is allowed, and only in the
                one state where the repetition IS the information: a connection
                that is trying. It stops the moment it succeeds or gives up. */}
            {connection === 'connecting' && !reduced && (
              <motion.span
                className={cn('absolute inset-0 rounded-full', TONES[connection])}
                animate={{ opacity: [0.9, 0.25, 0.9] }}
                transition={{ duration: 1.4, repeat: Infinity, ease: 'easeInOut' }}
              />
            )}
            <span className={cn('size-2 rounded-full', TONES[connection])} />
          </span>
          <span className="text-fg-dim text-2xs">{c.t(`conn.${connection}`)}</span>
        </div>

        <motion.span
          key={staleness(c, seconds)}
          initial={reduced ? false : { opacity: 0 }}
          animate={{ opacity: 1 }}
          transition={spring.snappy}
          className={cn('text-2xs', seconds > 90 ? 'text-warn' : 'text-fg-faint')}
        >
          {staleness(c, seconds)}
        </motion.span>
      </div>
    </motion.header>
  )
}
