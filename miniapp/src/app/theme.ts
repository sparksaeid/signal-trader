/**
 * Which half of the palette applies, and who decides.
 *
 * Three states, not two. **Auto** follows Telegram, which is the right default
 * because the app should not look like a stranger inside the client that opened
 * it. **Light** and **dark** are explicit overrides, and they exist because the
 * one thing worse than a wrong theme is a wrong theme you cannot change --
 * particularly on a screen where green and red carry the only colour semantics
 * in the product.
 *
 * The override wins over Telegram permanently, not until the next
 * `themeChanged`. A preference that keeps getting overwritten by the host is not
 * a preference.
 *
 * **Auto asks the host at the moment it is chosen.** It used to keep whatever
 * was already painted -- `preference === 'auto' ? get().scheme : preference` --
 * which is correct only by accident. Someone on a dark Telegram who tried light
 * and then moved back to «خودکار» stayed light forever: the store said auto, the
 * screen said light, and nothing would reconcile them until Telegram itself
 * happened to change theme. Auto has to *re-read* the host, not preserve the
 * override it is replacing.
 *
 * **There is one painter**, and it is `applyScheme`. This module used to carry
 * its own `paint()` that set `data-scheme` and stopped there, so every theme
 * change made from the settings screen repainted the app and left Telegram's
 * native header at the previous colour -- a light bar over a dark app.
 */

import { create } from 'zustand'

import { smooth } from '@/design/transition'
import { onThemeChanged } from '@/shared/telegram'
import { applyScheme, preferredScheme, type Scheme } from '@/shared/theme/applyTheme'

export type { Scheme }
export type ThemePreference = 'auto' | Scheme

const STORAGE_KEY = 'sst.theme'

function stored(): ThemePreference {
  try {
    const value = localStorage.getItem(STORAGE_KEY)
    if (value === 'light' || value === 'dark' || value === 'auto') return value
  } catch {
    // Private mode, or storage blocked. Auto is the safe answer.
  }
  return 'auto'
}

interface ThemeState {
  preference: ThemePreference
  /** What is actually painted -- the preference, or Telegram's answer under auto. */
  scheme: Scheme
  setPreference: (preference: ThemePreference) => void
  /** Called by the Telegram bridge. Ignored while an override is in force. */
  observeHost: (scheme: Scheme) => void
}

const initial = stored()

export const useTheme = create<ThemeState>((set, get) => ({
  preference: initial,
  // Not a hardcoded 'dark'. The store is read before `watchTheme` runs -- and
  // in tests, instead of it -- so its opening answer has to be the true one.
  scheme: initial === 'auto' ? preferredScheme() : initial,

  setPreference: (preference) => {
    try {
      localStorage.setItem(STORAGE_KEY, preference)
    } catch {
      // Nothing to do; the choice still applies for this session.
    }
    // Auto means "whatever Telegram says", so ask Telegram. See the note above:
    // reusing the painted scheme here is what made light -> auto a no-op.
    const scheme = preference === 'auto' ? preferredScheme() : preference
    if (get().preference === preference && get().scheme === scheme) return
    // Every colour in the application changes on this line. Cross-faded, so
    // the eye is carried from one palette to the other rather than being cut
    // to it -- see design/transition.ts.
    smooth(() => {
      applyScheme(scheme)
      set({ preference, scheme })
    })
  },

  observeHost: (scheme) => {
    if (get().preference !== 'auto') return
    // Telegram fires `themeChanged` for changes we do not care about -- an
    // accent colour, a background image -- and cross-fading the whole app in
    // answer to a repaint that changes nothing is a flicker with no cause.
    if (get().scheme === scheme) return
    // The host changed underneath us -- Telegram's own theme, or the system's.
    // Cross-faded for the same reason, and this is the case where it matters
    // most: nobody touched anything here, so an abrupt repaint has no cause
    // the viewer can see.
    smooth(() => {
      applyScheme(scheme)
      set({ scheme })
    })
  },
}))

/**
 * Paint once at boot, then follow the host for as long as auto is in force.
 *
 * This lives with the store rather than beside the painter because *following*
 * is a decision about the preference, and the painter should not have to know
 * there is one.
 *
 * **The boot paint and the following paint are separate, and they have to be.**
 * The previous shape called `observeHost` and then painted again itself, on
 * every event. Under auto that meant painting twice for one change -- and the
 * second paint was the damaging one: `observeHost` hands its mutation to
 * `startViewTransition`, which snapshots the document *before* running it, so a
 * synchronous repaint immediately afterwards applied the new palette ahead of
 * the snapshot and there was nothing left to cross-fade from. The transition ran
 * over two identical frames, which looks exactly like no transition at all.
 */
export function watchTheme(): () => void {
  const resolved = () => {
    const store = useTheme.getState()
    return store.preference === 'auto' ? preferredScheme() : store.preference
  }

  // Direct and unconditional: at boot there is nothing on screen to cross-fade
  // from, and `observeHost` correctly declines to repaint a scheme that already
  // matches -- which at boot is the common case.
  applyScheme(resolved())

  // Afterwards the store decides. An explicit choice ignores the host outright;
  // auto repaints only when the answer actually changed.
  const follow = () => {
    const store = useTheme.getState()
    if (store.preference !== 'auto') return
    store.observeHost(preferredScheme())
  }

  const stopTelegram = onThemeChanged(follow)
  const media =
    typeof window !== 'undefined' && window.matchMedia
      ? window.matchMedia('(prefers-color-scheme: dark)')
      : null
  media?.addEventListener('change', follow)

  return () => {
    stopTelegram()
    media?.removeEventListener('change', follow)
  }
}
