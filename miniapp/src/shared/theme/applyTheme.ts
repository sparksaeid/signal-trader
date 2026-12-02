/**
 * Telegram is asked exactly one question: light or dark.
 *
 * An earlier version mapped nine `themeParams` colours onto our variables, so
 * the app wore whatever palette the user had installed. That was reversed on
 * 2026-08-29: a palette taken from a theme we did not design cannot avoid
 * looking like a theme we did not design, and a custom Telegram theme can make
 * an equity curve unreadable. The palette is now ours, in `design/tokens.css`,
 * and this file chooses which half of it applies.
 *
 * **The choice is made from measured luminance, not from `colorScheme`.** Custom
 * Telegram themes routinely disagree with their own flag -- a "light" theme with
 * a near-black background is common -- and getting this wrong means dark text on
 * a dark bar. The background colour cannot lie about how bright it is.
 *
 * What is still sent *back* to Telegram is the header and background colour, so
 * the native chrome above the webview matches the app rather than framing it.
 * That is why `applyScheme` is the only function allowed to paint: `app/theme.ts`
 * carried a second, shorter one that set `data-scheme` and skipped these two
 * calls, so a theme change made from the settings screen left the native bar
 * above the app at the colour it had before.
 *
 * Deciding *which* scheme applies is `app/theme.ts`'s job, not this file's. This
 * one reads the host and paints; it holds no preference and no state.
 */

import { webApp } from '@/shared/telegram'

export type Scheme = 'light' | 'dark'

function luminance(hex: string): number {
  const match = /^#?([\da-f]{6})$/i.exec(hex.trim())
  if (!match) return 1
  const value = parseInt(match[1], 16)
  const [r, g, b] = [(value >> 16) & 255, (value >> 8) & 255, value & 255].map((channel) => {
    const s = channel / 255
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4
  }) as [number, number, number]
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

/** What Telegram, or the browser, thinks the person wants. */
export function preferredScheme(): Scheme {
  const params = webApp()?.themeParams ?? {}
  if (params.bg_color) return luminance(params.bg_color) < 0.5 ? 'dark' : 'light'

  // Outside Telegram -- a plain browser during development -- the OS setting is
  // the only signal there is, and it is a good one.
  if (typeof window !== 'undefined' && window.matchMedia) {
    return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'
  }
  return 'dark'
}

/** Paint one scheme, and tell Telegram's own chrome to match it. */
export function applyScheme(scheme: Scheme): void {
  const root = document.documentElement
  root.dataset.scheme = scheme
  root.style.colorScheme = scheme

  // Read back rather than hardcoded: the value belongs to tokens.css, and two
  // places holding one colour is how they come to disagree.
  const background = getComputedStyle(root).getPropertyValue('--bg').trim()
  if (!background) return

  const tg = webApp()
  tg?.setBackgroundColor?.(background)
  tg?.setHeaderColor?.(background)
}
