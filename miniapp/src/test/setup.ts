/**
 * What jsdom does not have, and what these tests need it to pretend.
 *
 * Everything stubbed here is a browser capability the components legitimately
 * use and jsdom legitimately lacks. Nothing here changes behaviour under test --
 * where a stub would change an outcome, the test asserts the outcome instead.
 */

import '@testing-library/jest-dom/vitest'
import { cleanup } from '@testing-library/react'
import { afterEach, beforeAll, vi } from 'vitest'

// The i18n singleton, initialised for its side effect. Components call
// `useTranslation`, and an uninitialised instance answers every lookup with the
// key itself -- so without this line the assertions would compare against
// "trades.bucket.open" and pass for the wrong reason.
import i18n from '@/shared/i18n'

beforeAll(() => {
  // Used by the measured indicators (segment, nav) and by every chart that
  // resizes. jsdom has no layout, so it never fires -- which is fine: the
  // components measure once on mount regardless.
  if (!('ResizeObserver' in globalThis)) {
    globalThis.ResizeObserver = class {
      observe() {}
      unobserve() {}
      disconnect() {}
    } as unknown as typeof ResizeObserver
  }

  // `in` narrows `window` to `never` on the false branch under TS's control-flow
  // analysis, so the check is done by value instead.
  if (typeof window.matchMedia !== 'function') {
    window.matchMedia = ((query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addEventListener: () => {},
      removeEventListener: () => {},
      addListener: () => {},
      removeListener: () => {},
      dispatchEvent: () => false,
    })) as unknown as typeof window.matchMedia
  }

  // Telegram's bridge is absent outside the client. The shim already degrades,
  // and asserting that it does is one of the tests.
  vi.stubGlobal('scrollTo', () => {})
})

afterEach(() => {
  cleanup()
  // Persian is the default, and a test that switches language must not decide
  // what the next one starts in. jsdom keeps localStorage for the whole file.
  if (i18n.language !== 'fa') void i18n.changeLanguage('fa')
  localStorage.removeItem('sst.lang')
})
