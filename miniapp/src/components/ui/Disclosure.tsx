/**
 * A section that stays folded until it is asked for, with its answer on the lid.
 *
 * The problem this solves is the target-share editor. It is five sliders, five
 * locks, five remove buttons, a stacked bar, two preset chips, an add button and
 * two notes -- about six hundred pixels of controls, inside a sheet that already
 * holds eleven settings, and it was open at all times whether or not the owner
 * had come to change it. Everything below it was a scroll away from everything
 * above it.
 *
 * **The summary is the point, not the chevron.** A disclosure that hides its
 * content behind a bare title makes the owner open it to find out whether they
 * needed to. So the collapsed state renders a caller-supplied summary -- for the
 * ladder, the ladder itself, drawn as one bar -- and opening it is for changing
 * the thing, not for seeing it. Folding a section must cost information the
 * owner does not have anyway.
 *
 * **Closed means unmounted.** `AnimatePresence` removes the children rather than
 * hiding them, so a folded section costs no DOM, no sliders, no layout and no
 * springs. On the box this runs on that is the difference between a sheet that
 * opens and a sheet that hitches, and it is why this is not a `max-height`
 * trick.
 *
 * **Tap, not hover.** A Telegram webview on a phone has no hover, and a section
 * that opens on one either never opens or opens on the tap meant for something
 * else.
 */

import { AnimatePresence, motion } from 'motion/react'
import { useId, useState, type ReactNode } from 'react'

import { cn } from '@/design/cn'
import { haptic } from '@/design/haptics'
import { PRESS_SCALE_WIDE, prefersReducedMotion, spring } from '@/design/motion'

export function Disclosure({
  title,
  /** Rendered beside the title while closed: the value, not a description. */
  summary,
  /** Always visible, under the title row. The ladder bar goes here. */
  preview,
  defaultOpen = false,
  children,
  className,
}: {
  title: string
  summary?: ReactNode
  preview?: ReactNode
  defaultOpen?: boolean
  children: ReactNode
  className?: string
}) {
  const [open, setOpen] = useState(defaultOpen)
  const id = useId()
  const reduced = prefersReducedMotion()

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
        className="w-full cursor-pointer px-3 py-2.5 text-start"
      >
        {/* 48px of row before the preview: the size a thumb hits without aiming. */}
        <span className="flex min-h-7 w-full items-center gap-3">
          <span className="text-fg min-w-0 flex-1 text-xs font-medium">{title}</span>
          {summary ? <span className="shrink-0">{summary}</span> : null}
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
        </span>
        {preview ? <span className="mt-2 block">{preview}</span> : null}
      </motion.button>

      <AnimatePresence initial={false}>
        {open && (
          <motion.div
            id={id}
            initial={reduced ? false : { height: 0, opacity: 0 }}
            animate={{ height: 'auto', opacity: 1 }}
            exit={{ height: 0, opacity: 0, transition: { duration: 0.12 } }}
            transition={spring.standard}
            className="overflow-hidden"
          >
            <div className="border-line mx-3 border-t py-3">{children}</div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  )
}
