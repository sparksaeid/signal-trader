/**
 * A bottom sheet you can throw away.
 *
 * The most-used surface in this app after the cards themselves: every position,
 * every signal and every settings form opens into one. Which is why it is worth
 * getting the physics right rather than reaching for a modal.
 *
 * **Three defects lived here at once, and the client felt all three.** They are
 * worth writing down because each is a different way for a correct-looking
 * component to be wrong.
 *
 * *It did not animate in or out.* The panel was given `style={{ y }}` for the
 * drag **and** `initial`/`animate`/`exit` for the transition. An inline style
 * wins: the animation ran and its output was thrown away every frame, so the
 * sheet teleported. Driving that same `MotionValue` imperatively instead fixed
 * the teleport and introduced a subtler one -- the spring and the drag layer both
 * claimed the value and it settled partway, stuck at 587 pixels down.
 *
 * **And the animation library would not write the value.** `initial` applied and
 * `animate` never did -- with drag, without drag, with a shared spring, with an
 * inlined one, on the panel and on a bare wrapper around it. Three components in
 * this app have now hit the same wall, and the rule the segmented control
 * arrived at applies here too: *the things that break are the ones that did not
 * need a library.*
 *
 * A slide is a **keyframe animation**. Not a transition: a transition needs its
 * two states applied in two separate paints, which turns a mount into a
 * frame-timing dance -- and that dance is what the animation library was
 * supposed to spare us. A keyframe plays when the element appears and there is
 * nothing left to get wrong. Motion keeps the drag, which is the part that
 * genuinely needs it: velocity, elastic constraints, snap-back.
 *
 * *It could not be dragged down.* The body scrolls, and a scrollable child eats
 * the gesture before the sheet sees it. The drag now starts from the grabber and
 * the header -- a named handle, the way every native sheet does it -- so pulling
 * the content scrolls the content and pulling the top dismisses the sheet.
 *
 * *The nav flashed over it.* The layer scale puts sheets at 40 and the nav at 30,
 * so this looked impossible. But `PullToRefresh` wraps each screen in a
 * transformed element, and **a transform creates a stacking context**: the
 * sheet's 40 was being compared against its siblings inside that context, not
 * against the nav in the root one. No z-index could have fixed it. The sheet is
 * portalled to `document.body` now, which is the only real answer -- a modal
 * surface must not be a descendant of the thing it covers.
 *
 * The physics that were always right: dragging tracks the thumb one-to-one, and
 * letting go asks two questions -- far enough, or fast enough. A sheet that only
 * checks distance feels stuck when flicked; one that only checks velocity
 * dismisses on a brush. Pulling *up* gets a fifth of the movement it asks for,
 * which is how the thumb learns it has reached the top without a bounce saying
 * so. And the page behind scales and dims, because that is what makes dismissing
 * feel like going back rather than like navigating away.
 */

import { motion, useDragControls, useMotionValue } from 'motion/react'
import { useEffect, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'

import { cn } from '@/design/cn'
import { haptic } from '@/design/haptics'
import { prefersReducedMotion } from '@/design/motion'

/** Past this many pixels, or this many pixels per second, it goes. */
const DISMISS_DISTANCE = 110
const DISMISS_VELOCITY = 520

export interface SheetProps {
  open: boolean
  onClose: () => void
  title?: string
  /** Sticks to the bottom, above the safe area. For the one action a sheet is for. */
  footer?: ReactNode
  children: ReactNode
  className?: string
}

export function Sheet({ open, onClose, title, footer, children, className }: SheetProps) {
  const controls = useDragControls()
  const reduced = prefersReducedMotion()

  // The backdrop's own value, not the panel's. Fed from `onDrag` so a
  // half-dismissed sheet still looks half-dismissed, without putting a second
  // claimant on the position Motion is animating.
  const pulled = useMotionValue(0)
  const [dimmed, setDimmed] = useState(0.55)

  // Mounted covers the exit: `open` goes false immediately, and the element has
  // to stay in the tree long enough to slide out.
  const [mounted, setMounted] = useState(open)

  useEffect(() => {
    if (open) {
      setMounted(true)
      haptic.surface()
      return
    }
    // Stay in the tree while the exit keyframe plays, then leave.
    const timer = window.setTimeout(() => setMounted(false), 240)
    return () => window.clearTimeout(timer)
  }, [open])

  useEffect(() => {
    if (!open) return

    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)

    // The page behind must not scroll while a sheet is over it -- the single
    // most common way a modal on a phone feels broken.
    const previous = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      window.removeEventListener('keydown', onKey)
      document.body.style.overflow = previous
    }
  }, [open, onClose])

  if (typeof document === 'undefined') return null

  return createPortal(
    <>
      {mounted && (
        <>
          <motion.div
            className={cn(
              'fixed inset-0 bg-black motion-safe:transition-opacity motion-safe:duration-200',
              'veil-in',
            )}
            style={{
              zIndex: 'var(--z-sheet)',
              // While a drag is in flight the backdrop follows the thumb, so a
              // half-dismissed sheet looks half-dismissed.
              opacity: open ? dimmed : 0,
            }}
            onClick={onClose}
            aria-hidden
          />

          {/* Outer: the slide, in CSS. `entered` flips on the frame after mount,
              which is what gives the transition something to interpolate from. */}
          <div
            className={cn(
              'fixed inset-x-0 bottom-0 will-change-transform',
              open ? 'sheet-in' : 'sheet-out',
            )}
            style={{ zIndex: 'var(--z-sheet)' }}
          >
            {/* Inner: the gesture. Its own element, so the drag axis and the
              entrance axis never belong to the same owner. */}
            <motion.div
              role="dialog"
              aria-modal="true"
              aria-label={title}
              className={cn(
                'bg-surface rounded-t-xl border-t',
                'shadow-[var(--shadow-lifted)]',
                className,
              )}
              style={{ maxHeight: '88vh', borderColor: 'var(--glass-line)' }}
              drag={reduced ? false : 'y'}
              // The gesture starts from the handle, never from the body: the body
              // scrolls, and a scrollable child swallows the drag before the sheet
              // sees it.
              dragListener={false}
              dragControls={controls}
              dragConstraints={{ top: 0, bottom: 0 }}
              dragElastic={{ top: 0.2, bottom: 1 }}
              dragSnapToOrigin
              onDrag={(_, info) => {
                const offset = Math.max(0, info.offset.y)
                pulled.set(offset)
                setDimmed(Math.max(0, 0.55 * (1 - offset / 360)))
              }}
              onDragEnd={(_, info) => {
                pulled.set(0)
                setDimmed(0.55)
                if (info.offset.y > DISMISS_DISTANCE || info.velocity.y > DISMISS_VELOCITY) {
                  onClose()
                }
              }}
            >
              {/* The handle. Wide enough to aim at, and the only affordance that
                says this thing is draggable before it has been dragged -- so it
                is also the only place the drag begins. */}
              <div
                onPointerDown={(event) => controls.start(event)}
                className="cursor-grab touch-none active:cursor-grabbing"
              >
                <div className="flex justify-center pt-2.5 pb-1">
                  <span className="bg-line-strong h-1 w-9 rounded-full" aria-hidden />
                </div>

                {title ? (
                  <header className="border-line border-b px-5 pt-2 pb-3">
                    <h2 className="text-md font-semibold">{title}</h2>
                  </header>
                ) : null}
              </div>

              <div
                className="overflow-y-auto overscroll-contain px-5 py-4"
                style={{ maxHeight: footer ? '58vh' : '70vh' }}
              >
                {children}
              </div>

              {footer ? (
                <footer
                  className="border-line border-t px-5 pt-3"
                  style={{ paddingBottom: 'calc(var(--safe-bottom) + var(--space-5))' }}
                >
                  {footer}
                </footer>
              ) : (
                <div style={{ height: 'calc(var(--safe-bottom) + var(--space-4))' }} />
              )}
            </motion.div>
          </div>
        </>
      )}
    </>,
    document.body,
  )
}
