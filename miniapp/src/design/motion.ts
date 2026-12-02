/**
 * The motion system.
 *
 * Physics, not durations, for anything that moves in space. Durations only for
 * colour and opacity, which have no momentum to model.
 *
 * **The law every animation answers to.** Motion needs a *reason*, and there are
 * three: **continuity** (where did this come from, where did it go, what
 * changed), **response** (the interface answering a touch), and **character**
 * (no informational job at all -- it is here because someone cared). All three
 * are legitimate. What is not legitimate is motion that answers none of them,
 * and the test is to watch it twice: if the second viewing makes the app feel
 * *cheaper*, it goes.
 *
 * Character motion is disciplined rather than rationed. It never loops -- the
 * one absolute, because something that repeats forever stops being character and
 * becomes wallpaper. It never delays the user. It is never the loudest thing on
 * screen; the data is. And it is never the only way something is communicated,
 * which `prefers-reduced-motion` turns from a principle into a test.
 */

import type { Transition } from 'motion/react'

/**
 * Four springs, and each one has a job.
 *
 * Stiffness and damping rather than duration and easing: a spring interrupted
 * mid-flight continues from where it is with the velocity it has, which is what
 * makes a dragged sheet feel attached to the thumb rather than animated at it.
 */
export const spring = {
  /** Cards, list items, the nav pill. The default; reach for this first. */
  standard: { type: 'spring', stiffness: 400, damping: 32, mass: 0.9 },
  /** Press release, toggles, segment changes. Quick and settled. */
  snappy: { type: 'spring', stiffness: 550, damping: 30, mass: 0.7 },
  /** Bottom sheets and modals. Heavier, because they are bigger objects. */
  sheet: { type: 'spring', stiffness: 260, damping: 30, mass: 1 },
  /** Hero numbers and chart reveals. Slow enough to be watched on purpose. */
  gentle: { type: 'spring', stiffness: 180, damping: 26, mass: 1 },
} as const satisfies Record<string, Transition>

/**
 * Colour and opacity, where a spring would be meaningless.
 *
 * Leaving is faster than entering on purpose: waiting for something you have
 * already dismissed is the most common way an interface feels slow.
 */
export const fade = {
  enter: { duration: 0.16, ease: [0.32, 0.72, 0, 1] },
  leave: { duration: 0.12, ease: [0.4, 0, 1, 1] },
} as const satisfies Record<string, Transition>

/**
 * How far a control yields under the thumb.
 *
 * Raised from 0.965: at that depth the movement was real and unnoticeable, which
 * is the worst of both. A press wants to be *felt* -- the client's word for the
 * old behaviour was "stiff" -- and four percent is the point where a thumb
 * registers give without the layout appearing to wobble.
 */
export const PRESS_SCALE = 0.96

/** A row or a wide surface, which needs less depth to read as pressed. */
export const PRESS_SCALE_WIDE = 0.985

/**
 * Press-down is instant and only the release springs.
 *
 * A transition on press-down is the single most common reason an app feels
 * laggy to the thumb: the finger is already down and the surface has not
 * acknowledged it yet. One frame, then physics on the way back.
 */
export const press = {
  whileTap: { scale: PRESS_SCALE, transition: { duration: 0 } },
  transition: spring.snappy,
} as const

/** Milliseconds between staggered children, and the cap. */
export const STAGGER_MS = 28
export const STAGGER_CAP = 8

/**
 * A stagger that stops staggering.
 *
 * Past eight items the delay stops reading as rhythm and starts reading as the
 * list being slow, so everything after the cap arrives together.
 */
export function stagger(index: number): number {
  return (Math.min(index, STAGGER_CAP) * STAGGER_MS) / 1000
}

/** Entering a list or a grid. Movement is small; the point is order, not travel. */
export const riseIn = {
  initial: { opacity: 0, y: 8 },
  animate: { opacity: 1, y: 0 },
  exit: { opacity: 0, y: -4, transition: fade.leave },
} as const

/** A value that changed, acknowledging itself without shouting. */
export const settle = {
  initial: { scale: 0.98 },
  animate: { scale: 1 },
  transition: spring.snappy,
} as const

/**
 * Whether the person using this has asked for less movement.
 *
 * Read at the call site rather than baked into a variant, because the honest
 * response differs: some motion collapses to a single frame and some should not
 * happen at all.
 *
 * **The query object is made once and then only read.** This used to call
 * `matchMedia` on every call, and the call sites are not occasional: it is read
 * once per render in a dozen components and once *per item* inside
 * `respectMotion`, which runs in the map that draws the target-share rungs. So
 * dragging one slider allocated a `MediaQueryList` per rung per frame. A live
 * `MediaQueryList` keeps its own `matches` up to date, so caching the object
 * costs nothing in correctness -- toggling the setting still takes effect on
 * the next render.
 */
let reduceQuery: MediaQueryList | null | undefined

export function prefersReducedMotion(): boolean {
  if (reduceQuery === undefined) {
    reduceQuery =
      typeof window !== 'undefined' && window.matchMedia
        ? window.matchMedia('(prefers-reduced-motion: reduce)')
        : null
  }
  return reduceQuery?.matches ?? false
}

/** The same transition, flattened when movement is unwelcome. */
export function respectMotion(transition: Transition): Transition {
  return prefersReducedMotion() ? { duration: 0 } : transition
}
