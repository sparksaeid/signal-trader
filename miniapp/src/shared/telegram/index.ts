/**
 * A small, typed wrapper over Telegram's WebApp bridge.
 *
 * Deliberately hand-rolled rather than an SDK dependency: the surface we need is
 * tiny, the bridge is stable, and every call has to degrade gracefully so the
 * app also runs in a plain browser during development.
 */

export type ThemeParams = Partial<
  Record<
    | 'bg_color'
    | 'text_color'
    | 'hint_color'
    | 'link_color'
    | 'button_color'
    | 'button_text_color'
    | 'secondary_bg_color'
    | 'section_bg_color'
    | 'section_separator_color'
    | 'header_bg_color',
    string
  >
>

type HapticStyle = 'light' | 'medium' | 'heavy' | 'rigid' | 'soft'

interface WebApp {
  initData: string
  colorScheme: 'light' | 'dark'
  themeParams: ThemeParams
  isExpanded: boolean
  ready(): void
  expand(): void
  disableVerticalSwipes?(): void
  setHeaderColor?(color: string): void
  setBackgroundColor?(color: string): void
  onEvent(event: string, handler: () => void): void
  offEvent(event: string, handler: () => void): void
  HapticFeedback?: {
    impactOccurred(style: HapticStyle): void
    selectionChanged(): void
    notificationOccurred(type: 'error' | 'success' | 'warning'): void
  }
}

declare global {
  interface Window {
    Telegram?: { WebApp?: WebApp }
  }
}

export const webApp = (): WebApp | undefined => window.Telegram?.WebApp

/** True inside Telegram, false in a browser tab. */
export const isTelegram = (): boolean => Boolean(webApp()?.initData !== undefined && webApp())

/**
 * Signals that the app is drawn, then claims the full viewport.
 *
 * `disableVerticalSwipes` matters more than it sounds: without it, a downward
 * drag inside a scrolling list closes the Mini App.
 */
export function initTelegram(): void {
  const tg = webApp()
  if (!tg) return
  tg.ready()
  tg.expand()
  tg.disableVerticalSwipes?.()
}

export function onThemeChanged(handler: () => void): () => void {
  const tg = webApp()
  if (!tg) return () => {}
  tg.onEvent('themeChanged', handler)
  return () => tg.offEvent('themeChanged', handler)
}

export const haptic = {
  select(): void {
    webApp()?.HapticFeedback?.selectionChanged()
  },
  tap(style: HapticStyle = 'light'): void {
    webApp()?.HapticFeedback?.impactOccurred(style)
  },
  notify(type: 'error' | 'success' | 'warning'): void {
    webApp()?.HapticFeedback?.notificationOccurred(type)
  },
}

/** Raw `initData` -- the string the backend HMAC-verifies to authenticate. */
export const initData = (): string => webApp()?.initData ?? ''
