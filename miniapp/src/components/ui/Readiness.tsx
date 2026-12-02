/**
 * The preflight, on a screen.
 *
 * `config/preflight.py` already checks all of this at startup -- database,
 * alembic head against the code, the master-key canary, proxy reachability, the
 * Telegram API, the Bot API, each account's exchange REST and websocket, clock
 * skew, the LLM, the Mini App bundle -- and renders a table into a log the client
 * will never read. That is a table only a developer can see, describing exactly
 * the thing a non-developer needs to know: **is this actually working right
 * now.**
 *
 * So it comes to the front. One line answers it, and the list underneath says
 * which part is not, in the order that matters: the things that stop trading
 * outright, then the things that degrade it, then the things that are merely
 * absent.
 *
 * **A check that could not be evaluated is not a pass.** `unknown` gets its own
 * state and its own colour, because "we could not reach the exchange to ask" and
 * "the exchange said yes" are different facts and collapsing them is how a
 * dashboard reports green while nothing works. Same reasoning as `GATE_ERROR` in
 * the deny codes: a check that did not answer has not passed.
 */

import { AnimatePresence, motion } from 'motion/react'
import { useState } from 'react'

import { cn } from '@/design/cn'
import { haptic } from '@/design/haptics'
import { prefersReducedMotion, spring, stagger } from '@/design/motion'
import { useCopy } from '@/shared/i18n/useCopy'

export type CheckState = 'ok' | 'warn' | 'fail' | 'unknown'

export interface Check {
  label: string
  state: CheckState
  /** What it means, in the owner's words. Shown when the list is open. */
  detail?: string
  /** Trading cannot happen without this one. */
  critical?: boolean
}

// Colour only. The word each state is called lives in the catalogue, keyed by
// the state itself -- a component that hard-codes a vocabulary is a component
// that can only ever speak one language.
const TONES: Record<CheckState, { dot: string; text: string }> = {
  ok: { dot: 'bg-long', text: 'text-long' },
  warn: { dot: 'bg-warn', text: 'text-warn' },
  fail: { dot: 'bg-short', text: 'text-short' },
  unknown: { dot: 'bg-fg-faint', text: 'text-fg-faint' },
}

export function Readiness({ checks }: { checks: Check[] }) {
  const c = useCopy()
  const [open, setOpen] = useState(false)
  const reduced = prefersReducedMotion()

  const failing = checks.filter((check) => check.state === 'fail')
  const blocking = failing.filter((check) => check.critical)
  const warning = checks.filter((check) => check.state === 'warn')
  const unknown = checks.filter((check) => check.state === 'unknown')

  // The headline state is the worst thing that is actually blocking, then the
  // worst thing that is not. An amber summary over a broken database would be a
  // screen lying politely.
  const overall: CheckState = blocking.length
    ? 'fail'
    : failing.length || warning.length
      ? 'warn'
      : unknown.length
        ? 'unknown'
        : 'ok'

  const headline = blocking.length
    ? c.t('ready.headline.fail')
    : failing.length || warning.length
      ? c.t('ready.headline.warn')
      : unknown.length
        ? c.t('ready.headline.unknown')
        : c.t('ready.headline.ok')

  return (
    <div className="bg-surface border-line overflow-hidden rounded-lg border shadow-[var(--shadow)]">
      <button
        type="button"
        onClick={() => {
          haptic.press()
          setOpen((value) => !value)
        }}
        className="flex w-full items-center gap-3 px-4 py-3.5 text-start"
      >
        <span className="relative flex size-2.5 shrink-0">
          {/* The only looping animation in the app, and only while something is
              actively wrong -- the repetition is the alarm, and it stops when
              the alarm does. */}
          {overall === 'fail' && !reduced && (
            <motion.span
              className={cn('absolute inset-0 rounded-full', TONES[overall].dot)}
              animate={{ opacity: [1, 0.3, 1] }}
              transition={{ duration: 1.6, repeat: Infinity, ease: 'easeInOut' }}
            />
          )}
          <span className={cn('size-2.5 rounded-full', TONES[overall].dot)} />
        </span>

        <span className="min-w-0 flex-1">
          <span className={cn('block text-sm font-medium', TONES[overall].text)}>{headline}</span>
          <span className="text-fg-faint mt-0.5 block text-2xs">
            {c.t('ready.summary', {
              ok: c.n(checks.filter((check) => check.state === 'ok').length),
              total: c.n(checks.length),
            })}
          </span>
        </span>

        <motion.span
          className="text-fg-faint shrink-0 text-xs"
          animate={{ rotate: open ? 180 : 0 }}
          transition={reduced ? { duration: 0 } : spring.snappy}
          aria-hidden
        >
          ⌄
        </motion.span>
      </button>

      <AnimatePresence initial={false}>
        {open && (
          <motion.div
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: 'auto', opacity: 1 }}
            exit={{ height: 0, opacity: 0, transition: { duration: 0.12 } }}
            transition={spring.standard}
            className="overflow-hidden"
          >
            <div className="border-line border-t">
              {checks.map((check, index) => (
                <motion.div
                  key={check.label}
                  initial={reduced ? false : { opacity: 0, x: 6 }}
                  animate={{ opacity: 1, x: 0 }}
                  transition={{ ...spring.standard, delay: stagger(index) }}
                  className="border-line flex items-start gap-3 border-b px-4 py-2.5 last:border-b-0"
                >
                  <span
                    className={cn('mt-1.5 size-1.5 shrink-0 rounded-full', TONES[check.state].dot)}
                    aria-hidden
                  />
                  <span className="min-w-0 flex-1">
                    <span className="flex items-center gap-2 text-sm">
                      {check.label}
                      {check.critical && check.state !== 'ok' && (
                        <span className="bg-short-wash text-short rounded-sm px-1.5 py-0.5 text-[9px]">
                          {c.t('ready.critical')}
                        </span>
                      )}
                    </span>
                    {check.detail ? (
                      <span className="text-fg-faint mt-0.5 block text-2xs leading-relaxed">
                        {check.detail}
                      </span>
                    ) : null}
                  </span>
                  <span className={cn('shrink-0 text-2xs', TONES[check.state].text)}>
                    {c.t(`ready.state.${check.state}`)}
                  </span>
                </motion.div>
              ))}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  )
}
