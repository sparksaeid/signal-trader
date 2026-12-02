/**
 * i18n. Persian is the default and the document is RTL by default; English is a
 * first-class alternative rather than an afterthought, which is why direction is
 * driven from the language rather than hardcoded in the HTML.
 */

import i18n from 'i18next'
import { initReactI18next } from 'react-i18next'

import { smooth } from '@/design/transition'

import en from '@/shared/i18n/locales/en.json'
import fa from '@/shared/i18n/locales/fa.json'

export const LANGUAGES = ['fa', 'en'] as const
export type Language = (typeof LANGUAGES)[number]

const STORAGE_KEY = 'sst.lang'

/**
 * Reading a preference must not be able to take the application down.
 *
 * `localStorage` does not merely return null when it is unavailable -- it
 * *throws*, with a `SecurityError`, in a private window, in a WebView with site
 * data blocked, and behind some corporate policies. This call happens at module
 * scope, before React exists, so an exception here is not a missing preference:
 * it is a white screen with nothing rendered and nothing logged. The theme store
 * already guarded its read; this one did not, and it is the earlier of the two.
 */
function initialLanguage(): Language {
  try {
    const saved = localStorage.getItem(STORAGE_KEY)
    if (saved && (LANGUAGES as readonly string[]).includes(saved)) return saved as Language
  } catch {
    // No stored preference is reachable. Fall through to the default.
  }
  // Persian either way, deliberately: the owner is Persian-speaking and English
  // is the deliberate choice, not the one a browser locale makes for them.
  return 'fa'
}

void i18n.use(initReactI18next).init({
  resources: { fa: { translation: fa }, en: { translation: en } },
  lng: initialLanguage(),
  fallbackLng: 'fa',
  interpolation: { escapeValue: false },
})

export function applyDirection(lang: string): void {
  const rtl = lang === 'fa'
  document.documentElement.lang = lang
  document.documentElement.dir = rtl ? 'rtl' : 'ltr'
}

applyDirection(i18n.language)

export function setLanguage(lang: Language): void {
  if (lang === i18n.language) return
  try {
    localStorage.setItem(STORAGE_KEY, lang)
  } catch {
    // The choice still applies for this session.
  }

  // Every word on screen changes here, and so does the direction they run in.
  // Cross-faded, because a hard cut between two mirrored layouts is the single
  // most jarring thing this app can do -- see design/transition.ts.
  smooth(() => {
    // Direction first, language second. Changing the language re-renders
    // components that measure their own layout (the nav indicator does); if the
    // document were still in the old direction at that moment, they would
    // measure a layout that is about to be mirrored.
    applyDirection(lang)
    void i18n.changeLanguage(lang)
  })
}

export default i18n
