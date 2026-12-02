/**
 * One hook for every piece of text a component renders.
 *
 * Before this, the screens held their own vocabulary: roughly five hundred lines
 * of Persian sitting in JSX, and `count(n, 'fa')` written out at thirty call
 * sites. The language switch worked -- direction flipped, the nav translated --
 * and the screens under it stayed Persian, which is the worst of both: an
 * English reader gets a layout that has changed and a language that has not.
 *
 * **What belongs in the catalogue and what does not.** Chrome and structural
 * labels do: headings, buttons, units, the sentences that explain a number. The
 * *values* do not -- an order's status, a deny reason, an exchange's name are
 * server vocabulary, and the server serves both languages from `/meta/enums`.
 *
 * There used to be a `demo.*` namespace holding the words for data the screens
 * had not been wired to yet. It is gone: every one of those keys either moved
 * to the section that owns it or was deleted because the server words it. A
 * catalogue with a "not real yet" corner is one where nobody can tell which
 * corner is which.
 *
 * **Why `tn` exists.** i18next picks a plural form from `count`, and it also
 * *renders* `{{count}}` with its own formatter -- which would put Latin digits
 * in a Persian sentence and break the digit rule the whole app follows: prices
 * and derived ratios stay Latin, counts and durations and dates go Persian.
 * So `count` selects the form and a separately formatted `{{n}}` supplies the
 * glyphs. `tn('reports.closedTrades', 74)` gets both right.
 */

import { useCallback, useMemo } from 'react'
import { useTranslation } from 'react-i18next'

import { count, type Language } from '@/shared/format'

export interface Copy {
  /** Straight lookup. `t('trades.title')`, `t('x', { name })`. */
  t: (key: string, vars?: Record<string, unknown>) => string
  /** The active language, in the shape the formatters take. */
  lang: Language
  /** A count, in the digits this language counts with. */
  n: (value: number) => string
  /** A phrase that agrees with a number: plural form from it, digits from `n`. */
  tn: (key: string, value: number, vars?: Record<string, unknown>) => string
  /**
   * The direction *words* run in, for a label sitting inside an LTR rail.
   *
   * Charts never mirror -- time and price run left to right in every language --
   * so their rails are pinned `dir="ltr"` and each label has to declare the
   * direction its own text reads in. That declaration used to be the literal
   * `dir="rtl"`, which was right in Persian and wrong the moment the app
   * learned a second language: it reversed English labels inside a chart.
   * Direction is about placement in one place and about language in the other,
   * and this is the language one.
   */
  textDir: 'rtl' | 'ltr'
}

export function useCopy(): Copy {
  const { t, i18n } = useTranslation()
  // `startsWith`, not equality: i18next may hand back a region ('en-GB'), and a
  // language it does not know at all should read as the default rather than
  // fall through to English.
  const lang: Language = i18n.language?.startsWith('en') ? 'en' : 'fa'

  const n = useCallback((value: number) => count(value, lang), [lang])

  const tn = useCallback(
    (key: string, value: number, vars?: Record<string, unknown>) =>
      t(key, { count: value, n: n(value), ...vars }),
    [t, n],
  )

  return useMemo(
    () => ({
      t: (key, vars) => t(key, vars ?? {}),
      lang,
      n,
      tn,
      textDir: lang === 'fa' ? ('rtl' as const) : ('ltr' as const),
    }),
    [t, lang, n, tn],
  )
}

/**
 * Latin digits to the ones this language counts with.
 *
 * For the fixture strings that are shaped like data rather than being data --
 * a clock time, a price inside an event detail. `Intl` cannot help: it formats
 * numbers, not "10:02". When 7.4 replaces the fixtures with timestamps this
 * goes away and `dateTime()` does the work properly.
 */
export function digits(text: string, lang: Language): string {
  if (lang !== 'fa') return text
  return text.replace(/[0-9]/g, (d) => '۰۱۲۳۴۵۶۷۸۹'[Number(d)])
}
