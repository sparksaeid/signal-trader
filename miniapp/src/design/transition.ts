/**
 * Changing something everywhere at once, without the flash.
 *
 * Theme and language are the two settings whose effect is total: one repaints
 * every colour in the app, the other rewrites every word *and* the direction
 * they run in. Both were instantaneous, and an instantaneous total change does
 * not read as fast -- it reads as a glitch, because nothing carries the eye from
 * the old screen to the new one. The client's word for it was "خشک": stiff.
 *
 * The View Transitions API is exactly the tool for this: it snapshots the
 * document, runs the mutation, and cross-fades the two. Where it is missing --
 * older WebViews, and Firefox -- the fallback is a brief window during which
 * colour properties transition, which covers the theme case (the loud one) and
 * costs nothing the rest of the time. Enabling that transition permanently would
 * make every hover and every press feel like it were dragging.
 *
 * Reduced motion skips both and mutates directly. A cross-fade is still motion.
 */

import { prefersReducedMotion } from '@/design/motion'

/** How long the fallback keeps colour transitions switched on. */
const FALLBACK_MS = 320

function fallback(mutate: () => void): void {
  const root = document.documentElement
  root.classList.add('is-crossfading')
  mutate()
  window.setTimeout(() => root.classList.remove('is-crossfading'), FALLBACK_MS)
}

export function smooth(mutate: () => void): void {
  if (typeof document === 'undefined' || prefersReducedMotion()) {
    mutate()
    return
  }

  // Feature-detected rather than trusted: the DOM lib types this as always
  // present, and in the WebViews this app actually ships inside it frequently
  // is not.
  if (typeof document.startViewTransition !== 'function') {
    fallback(mutate)
    return
  }

  try {
    const transition = document.startViewTransition(mutate)
    // A transition can be skipped before it ever animates -- another one was
    // already running, the tab is hidden, the document is mid-navigation -- and
    // `ready` rejects when it is. That rejection is not an error anybody can act
    // on (the mutation still ran; only the cross-fade was dropped), but left
    // unhandled it surfaces as `InvalidStateError: Transition was aborted` in
    // the console, where the next person to look will spend an afternoon on it.
    transition.ready.catch(() => {})
    transition.finished.catch(() => {})
  } catch {
    // Older implementations behind the same name. The change itself is not
    // optional, so it happens either way.
    fallback(mutate)
  }
}
