/**
 * Auto has to mean "ask Telegram", not "keep whatever is on screen".
 *
 * The client runs Telegram in dark. They moved the theme control to light,
 * looked at it, and moved it back to «خودکار» -- and the app stayed light. The
 * store said auto, the screen said light, and the two would not have agreed
 * again until Telegram itself happened to change theme, which for someone who
 * has settled on dark is never.
 *
 * The cause was one expression: `preference === 'auto' ? get().scheme : preference`.
 * Under auto it reused the scheme already painted -- the override it was being
 * asked to abandon. It is right on a cold start, which is exactly why nobody
 * caught it: the only path that exposes it is override-then-back.
 *
 * There were no tests over this file at all before this one.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

type Handler = () => void

/** A stand-in for the Telegram bridge, with a theme we can move. */
function telegram(scheme: 'light' | 'dark') {
  const handlers = new Set<Handler>()
  const bridge = {
    initData: '',
    colorScheme: scheme,
    // Luminance is what the app actually reads -- custom themes lie about
    // `colorScheme`, so `preferredScheme` measures the background instead.
    themeParams: { bg_color: scheme === 'dark' ? '#17212b' : '#ffffff' },
    isExpanded: true,
    ready: () => {},
    expand: () => {},
    setHeaderColor: vi.fn(),
    setBackgroundColor: vi.fn(),
    onEvent: (event: string, handler: Handler) => {
      if (event === 'themeChanged') handlers.add(handler)
    },
    offEvent: (_event: string, handler: Handler) => handlers.delete(handler),
  }
  window.Telegram = { WebApp: bridge as unknown as NonNullable<typeof window.Telegram>['WebApp'] }

  return {
    bridge,
    /** What Telegram does when the person changes their client theme. */
    switchTo(next: 'light' | 'dark') {
      bridge.colorScheme = next
      bridge.themeParams = { bg_color: next === 'dark' ? '#17212b' : '#ffffff' }
      for (const handler of handlers) handler()
    },
  }
}

/** A fresh module graph, because the store reads localStorage once at import. */
async function load() {
  vi.resetModules()
  return import('@/app/theme')
}

const painted = () => document.documentElement.dataset.scheme

beforeEach(() => {
  localStorage.removeItem('sst.theme')
  delete document.documentElement.dataset.scheme
  // `applyScheme` reads --bg back from the cascade and skips talking to
  // Telegram when there is none. jsdom loads no stylesheet, so it is set here.
  document.documentElement.style.setProperty('--bg', '#17212b')
})

afterEach(() => {
  delete window.Telegram
  vi.restoreAllMocks()
})

describe('the theme preference', () => {
  it('goes dark when auto is chosen on a dark Telegram', async () => {
    // The reported bug, in one test.
    const tg = telegram('dark')
    const { useTheme, watchTheme } = await load()
    watchTheme()

    useTheme.getState().setPreference('light')
    expect(painted(), 'the override applies').toBe('light')

    useTheme.getState().setPreference('auto')
    expect(painted(), 'auto must re-read the host, not keep the override').toBe('dark')
    expect(useTheme.getState().scheme).toBe('dark')
    expect(tg.bridge.themeParams.bg_color).toBe('#17212b')
  })

  it('goes light when auto is chosen on a light Telegram', async () => {
    // The mirror, so a fix that simply hardcodes dark cannot pass.
    telegram('light')
    const { useTheme, watchTheme } = await load()
    watchTheme()

    useTheme.getState().setPreference('dark')
    expect(painted()).toBe('dark')

    useTheme.getState().setPreference('auto')
    expect(painted()).toBe('light')
  })

  it('starts on the host scheme rather than a hardcoded one', async () => {
    telegram('light')
    const { useTheme } = await load()
    // Before `watchTheme` has run: components read the store during the first
    // render, and an opening answer of "dark" on a light client is a flash.
    expect(useTheme.getState().scheme).toBe('light')
  })

  it('keeps an explicit choice when Telegram changes underneath it', async () => {
    // The other half of the contract. A preference the host overwrites is not
    // a preference.
    const tg = telegram('dark')
    const { useTheme, watchTheme } = await load()
    watchTheme()

    useTheme.getState().setPreference('light')
    tg.switchTo('dark')

    expect(painted(), 'the host must not win over an explicit choice').toBe('light')
    expect(useTheme.getState().scheme).toBe('light')
  })

  it('follows Telegram while auto is in force', async () => {
    const tg = telegram('light')
    const { useTheme, watchTheme } = await load()
    watchTheme()
    expect(painted()).toBe('light')

    tg.switchTo('dark')
    expect(painted()).toBe('dark')
    expect(useTheme.getState().scheme).toBe('dark')
  })

  it('stops following once the subscription is dropped', async () => {
    const tg = telegram('light')
    const { watchTheme } = await load()
    const stop = watchTheme()
    stop()

    tg.switchTo('dark')
    expect(painted(), 'a torn-down watcher must not still repaint').toBe('light')
  })

  it('remembers the choice across a reload', async () => {
    telegram('dark')
    const first = await load()
    first.watchTheme()
    first.useTheme.getState().setPreference('light')

    const second = await load()
    expect(second.useTheme.getState().preference).toBe('light')
    second.watchTheme()
    expect(painted(), 'a stored override still beats a dark host').toBe('light')
  })

  it('repaints the Telegram chrome, not just the document', async () => {
    // The second bug in this file: the store carried a private `paint()` that
    // set `data-scheme` and nothing else, so the native bar above the webview
    // kept the colour of the theme the owner had just left.
    const tg = telegram('dark')
    const { useTheme, watchTheme } = await load()
    watchTheme()
    tg.bridge.setHeaderColor.mockClear()
    tg.bridge.setBackgroundColor.mockClear()

    useTheme.getState().setPreference('light')

    expect(tg.bridge.setHeaderColor).toHaveBeenCalled()
    expect(tg.bridge.setBackgroundColor).toHaveBeenCalled()
  })

  it('does not repaint when the host reports a change that changes nothing', async () => {
    // Telegram fires `themeChanged` for an accent colour or a chat background.
    // Cross-fading the whole app in answer to those is a flicker with no cause.
    const tg = telegram('dark')
    const { watchTheme } = await load()
    watchTheme()
    tg.bridge.setHeaderColor.mockClear()

    tg.switchTo('dark')

    expect(tg.bridge.setHeaderColor).not.toHaveBeenCalled()
  })

  it('survives storage being unavailable', async () => {
    // The Telegram in-app browser in private mode throws on both calls.
    const boom = () => {
      throw new Error('denied')
    }
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(boom)
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(boom)
    telegram('dark')

    const { useTheme, watchTheme } = await load()
    watchTheme()
    expect(painted()).toBe('dark')

    expect(() => useTheme.getState().setPreference('light')).not.toThrow()
    expect(painted(), 'the choice still applies for this session').toBe('light')
  })

  it('falls back to the OS outside Telegram', async () => {
    // A plain browser tab during development. `matchMedia` is the only signal.
    vi.spyOn(window, 'matchMedia').mockImplementation(
      (query: string) =>
        ({
          matches: query.includes('dark'),
          media: query,
          onchange: null,
          addEventListener: () => {},
          removeEventListener: () => {},
          addListener: () => {},
          removeListener: () => {},
          dispatchEvent: () => false,
        }) as unknown as MediaQueryList,
    )

    const { watchTheme } = await load()
    watchTheme()
    expect(painted()).toBe('dark')
  })
})
