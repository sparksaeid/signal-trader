/**
 * Turning wire values into something readable, and the digit rule.
 *
 * **Prices, quantities and percentages keep Latin digits in both languages.**
 * The owner reads Persian, but a price is compared against the exchange's own
 * app and pasted into a calculator, and Persian-Indic digits make both harder
 * while buying nothing. This contradicts the original plan line about
 * `Intl.NumberFormat` with Persian digits, and the contradiction is deliberate.
 *
 * **Counts, dates and durations use Persian digits in `fa`** -- those are prose,
 * and prose in Persian written with Latin numerals looks like a translation that
 * did not finish.
 *
 * **Dates in `fa` are Jalali**, in the owner's timezone. An app that shows a
 * Persian speaker a Gregorian date is a translated app, not a Persian one.
 *
 * Amounts arrive as strings, never as JSON numbers -- the server refuses to send
 * them any other way -- so parsing is explicit and a bad value renders as an
 * em dash rather than as `NaN`.
 */

/** What an absent value looks like. Distinguishable from a zero at a glance. */
export const MISSING = '—'

const LATIN = 'en-US'

export type Language = 'fa' | 'en'

function toNumber(value: string | number | null | undefined): number | null {
  if (value === null || value === undefined || value === '') return null
  const parsed = typeof value === 'number' ? value : Number(value)
  return Number.isFinite(parsed) ? parsed : null
}

/**
 * A quantity, grouped, with trailing zeros gone.
 *
 * `maxFraction` is a ceiling rather than a promise: a value that would round
 * away to nothing is shown with the precision it needs, because "0" where the
 * truth is 0.0000012 is the kind of wrong that gets acted on.
 */
export function number(
  value: string | number | null | undefined,
  { maxFraction = 8, minFraction = 0 }: { maxFraction?: number; minFraction?: number } = {},
): string {
  const parsed = toNumber(value)
  if (parsed === null) return MISSING

  const rounded = Number(parsed.toFixed(maxFraction))
  if (rounded === 0 && parsed !== 0) {
    return parsed.toPrecision(2).replace(/e[+-]\d+$/i, '')
  }
  return new Intl.NumberFormat(LATIN, {
    minimumFractionDigits: minFraction,
    maximumFractionDigits: maxFraction,
  }).format(parsed)
}

/** A USDT amount: two decimals, unless two decimals would say zero. */
export function money(value: string | number | null | undefined, fraction = 2): string {
  return number(value, { maxFraction: fraction, minFraction: fraction })
}

/**
 * A P&L figure, always carrying its sign.
 *
 * The plus in front of a profit is not decoration. This is read on a lock screen
 * at a glance, and "12.40" and "-12.40" differ by one glyph that RTL layout is
 * entitled to move -- which is why the whole number is direction-isolated.
 */
export function signed(value: string | number | null | undefined, fraction = 2): string {
  const parsed = toNumber(value)
  if (parsed === null) return MISSING
  const body = money(Math.abs(parsed), fraction)
  if (parsed > 0) return `+${body}`
  if (parsed < 0) return `-${body}`
  return body
}

/** A percentage, stored as written: 2.5 means 2.5%. */
export function percent(value: string | number | null | undefined, fraction = 2): string {
  const parsed = toNumber(value)
  if (parsed === null) return MISSING
  return `${number(parsed, { maxFraction: fraction })}%`
}

/** Which direction a value points, for colour and for the label beside it. */
export function direction(value: string | number | null | undefined): 'up' | 'down' | 'flat' {
  const parsed = toNumber(value)
  if (parsed === null || parsed === 0) return 'flat'
  return parsed > 0 ? 'up' : 'down'
}

// ---------------------------------------------------------------------------
// Prose numbers, which do follow the language
// ---------------------------------------------------------------------------

/** A count, in the language's own digits. Three positions, not 3 positions. */
export function count(value: number, language: Language): string {
  return new Intl.NumberFormat(language === 'fa' ? 'fa-IR' : LATIN).format(value)
}

// ---------------------------------------------------------------------------
// Time
// ---------------------------------------------------------------------------

/**
 * A date and time in the owner's calendar and timezone.
 *
 * `fa-IR-u-ca-persian` is what makes this Jalali. The timezone comes from the
 * owner row rather than the device, because a report's "today" is the owner's
 * day -- the same reason the server warms those zones at startup.
 */
export function dateTime(
  iso: string | null | undefined,
  language: Language,
  timeZone: string,
  options: Intl.DateTimeFormatOptions = { dateStyle: 'medium', timeStyle: 'short' },
): string {
  if (!iso) return MISSING
  const at = new Date(iso)
  if (Number.isNaN(at.getTime())) return MISSING
  const locale = language === 'fa' ? 'fa-IR-u-ca-persian' : 'en-GB'
  return new Intl.DateTimeFormat(locale, { ...options, timeZone }).format(at)
}

/** Just the clock, for a row where the date is already in the header. */
export function timeOnly(
  iso: string | null | undefined,
  language: Language,
  timeZone: string,
): string {
  return dateTime(iso, language, timeZone, { hour: '2-digit', minute: '2-digit' })
}

const RELATIVE_STEPS: [Intl.RelativeTimeFormatUnit, number][] = [
  ['second', 60],
  ['minute', 60],
  ['hour', 24],
  ['day', 7],
  ['week', 4.348],
  ['month', 12],
  ['year', Infinity],
]

/**
 * "Three minutes ago", in the reader's language.
 *
 * Rendered from a shared thirty-second interval rather than a timer per row:
 * a feed of forty signals with forty timers is forty re-renders a second for a
 * word that changes once a minute.
 */
export function relativeTime(
  iso: string | null | undefined,
  language: Language,
  now: number = Date.now(),
): string {
  if (!iso) return MISSING
  const at = new Date(iso).getTime()
  if (Number.isNaN(at)) return MISSING

  const formatter = new Intl.RelativeTimeFormat(language === 'fa' ? 'fa-IR' : 'en-GB', {
    numeric: 'auto',
  })
  let delta = (at - now) / 1000
  for (const [unit, span] of RELATIVE_STEPS) {
    if (Math.abs(delta) < span) return formatter.format(Math.round(delta), unit)
    delta /= span
  }
  return formatter.format(Math.round(delta), 'year')
}

// `duration()` used to live here. It appended a raw English unit name to a
// localised numeral -- "۴ hour" in Persian -- and nothing ever called it. Ages
// are phrased in the catalogue now (`trades.age.*`, `signals.ago.*`), where the
// unit is part of the sentence and each language writes its own.
