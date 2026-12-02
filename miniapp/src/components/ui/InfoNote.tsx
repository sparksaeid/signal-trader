/**
 * A question the owner can tap to have answered.
 *
 * **The first version was a bare "i" and nobody would have tapped it.** Twenty
 * pixels square, in the same dim grey as the paragraph beside it, with no label
 * and no chevron -- so it read as punctuation attached to that paragraph rather
 * than as a control, and it was less than half the size a finger can reliably
 * hit. An explanation nobody can find is an explanation that is not there.
 *
 * So this is a row, in the shape the rest of the app already uses for "tap this
 * and something opens": full width, a real tap target, the label as a visible
 * question, and a chevron that turns. Nothing here has to be learned.
 *
 * **Tap, not hover.** This runs in a Telegram webview on a phone, where there
 * is no hover: a tooltip bound to it either never opens, or opens on the tap
 * that was meant for something else.
 *
 * **It stays open until tapped again**, because an explanation that vanishes
 * when the reader glances away is one they have to earn twice.
 */

import { AnimatePresence, motion } from 'motion/react'
import { useId, useState } from 'react'

import { cn } from '@/design/cn'
import { haptic } from '@/design/haptics'
import { PRESS_SCALE_WIDE, spring } from '@/design/motion'

export function InfoNote({
  question,
  children,
  className,
}: {
  /** Shown, not just announced: it says what tapping will tell you. */
  question: string
  children: React.ReactNode
  className?: string
}) {
  const [open, setOpen] = useState(false)
  const id = useId()

  return (
    <div className={cn('bg-surface-2 border-line overflow-hidden rounded-md border', className)}>
      <motion.button
        type="button"
        aria-expanded={open}
        aria-controls={id}
        whileTap={{ scale: PRESS_SCALE_WIDE, transition: { duration: 0 } }}
        transition={spring.snappy}
        onClick={() => {
          haptic.select()
          setOpen((value) => !value)
        }}
        // min-h-12 is 48px: comfortably past the size a thumb hits without
        // aiming, which the 20px icon this replaced was not.
        className="flex min-h-12 w-full cursor-pointer items-center gap-3 px-3 py-2.5 text-start"
      >
        <span
          aria-hidden
          className={cn(
            'grid size-7 shrink-0 place-items-center rounded-full transition-colors',
            // Tinted rather than grey. The whole failure of the last version
            // was being the same colour as the text it sat beside.
            open ? 'bg-accent text-white' : 'bg-accent-wash text-accent',
          )}
        >
          <svg viewBox="0 0 24 24" className="size-4" fill="none" stroke="currentColor">
            <circle cx="12" cy="12" r="9" strokeWidth="1.7" />
            <path d="M12 11v5" strokeWidth="2.2" strokeLinecap="round" />
            <circle cx="12" cy="7.6" r="1.1" fill="currentColor" stroke="none" />
          </svg>
        </span>

        <span className="text-fg min-w-0 flex-1 text-xs leading-snug font-medium">{question}</span>

        <motion.span
          aria-hidden
          animate={{ rotate: open ? 180 : 0 }}
          transition={spring.snappy}
          className="text-fg-faint shrink-0"
        >
          <svg viewBox="0 0 24 24" className="size-4" fill="none" stroke="currentColor">
            <path d="m6 9 6 6 6-6" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        </motion.span>
      </motion.button>

      <AnimatePresence initial={false}>
        {open && (
          <motion.div
            id={id}
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: 'auto', opacity: 1 }}
            exit={{ height: 0, opacity: 0, transition: { duration: 0.12 } }}
            transition={spring.standard}
            className="overflow-hidden"
          >
            <p className="border-line text-fg-dim mx-3 border-t py-2.5 text-2xs leading-relaxed">
              {children}
            </p>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  )
}
