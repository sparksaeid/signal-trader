/**
 * The two catalogues, checked against each other.
 *
 * A missing key does not throw and does not blank the screen: i18next falls
 * back, and where the fallback is Persian an English reader gets a Persian
 * sentence in the middle of an English page. That is exactly the failure this
 * whole pass existed to remove, and it is the kind that gets reintroduced one
 * key at a time by someone adding a feature in one language.
 *
 * So the shapes have to match exactly, and the values have to actually differ:
 * a key copied across untranslated passes a "both files have it" check and
 * fails a reader.
 */

import { describe, expect, it } from 'vitest'

import en from '@/shared/i18n/locales/en.json'
import fa from '@/shared/i18n/locales/fa.json'

type Tree = { [key: string]: string | Tree }

function leaves(tree: Tree, prefix = ''): Map<string, string> {
  const out = new Map<string, string>()
  for (const [key, value] of Object.entries(tree)) {
    const path = prefix ? `${prefix}.${key}` : key
    if (typeof value === 'string') out.set(path, value)
    else for (const [k, v] of leaves(value, path)) out.set(k, v)
  }
  return out
}

const FA = leaves(fa as Tree)
const EN = leaves(en as Tree)

/**
 * Keys whose two sides are legitimately identical.
 *
 * Two kinds, and nothing else may join them.
 *
 * A **name**: a side is written `Long` on the exchange, in both languages, and
 * translating it would invent a word the venue does not use.
 *
 * A **figure with a symbol**: `{{n}}x` and `{{n}} USDT` carry all their meaning
 * in the number, which `tn` has already rendered in the right digits, and `x`
 * and `USDT` are symbols rather than words. Anything with an actual word in it
 * does not belong here.
 */
const SAME_IN_BOTH = new Set([
  'enums.side.long',
  'enums.side.short',
  'settings.gates.maxLeverage.value',
  'settings.gates.leverage.value',
  'settings.gates.maxOpen.value',
  'settings.gates.dailyStops.value',
  'settings.gates.maxEntries.value',
  'settings.gates.maxOpenPerSymbol.value',
  // A price and a quantity with a separator between them. Both keep Latin
  // digits by the rule above, and the middle dot is punctuation.
  'trades.event.fillDetail',
])

describe('the catalogues', () => {
  it('have exactly the same keys', () => {
    const onlyFa = [...FA.keys()].filter((key) => !EN.has(key))
    const onlyEn = [...EN.keys()].filter((key) => !FA.has(key))

    expect(onlyFa, 'keys present in Persian and missing in English').toEqual([])
    expect(onlyEn, 'keys present in English and missing in Persian').toEqual([])
  })

  it('say something different on each side', () => {
    const untranslated = [...FA.entries()]
      .filter(([key]) => !SAME_IN_BOTH.has(key))
      .filter(([key, value]) => EN.get(key) === value)
      .map(([key]) => key)

    expect(untranslated, 'copied across rather than translated').toEqual([])
  })

  it('interpolate the same variables on both sides', () => {
    // `{{n}}` on one side and `{{count}}` on the other renders the literal
    // braces to whichever reader got the wrong one -- a defect no type can
    // catch, because the variable names live inside a string.
    const names = (text: string) => [...text.matchAll(/\{\{(\w+)/g)].map((match) => match[1]).sort()

    const mismatched = [...FA.entries()]
      .filter(([key, value]) => {
        const other = EN.get(key)
        return other !== undefined && names(value).join() !== names(other).join()
      })
      .map(([key]) => key)

    expect(mismatched, 'different placeholders on each side').toEqual([])
  })

  it('keeps the English catalogue free of Persian', () => {
    // The reverse is deliberately not asserted: the Persian catalogue is full
    // of Latin on purpose -- `USDT`, `Long`, `BingX`, `CSV`. Those are names,
    // and a name does not translate.
    const persian = /[؀-ۿ]/
    const leaked = [...EN.entries()].filter(([, value]) => persian.test(value)).map(([key]) => key)

    expect(leaked, 'Persian characters in the English catalogue').toEqual([])
  })

  it('gives every plural key both an _one and an _other form', () => {
    // i18next resolves `key_one` / `key_other` from the count. Ship only one of
    // them and the lookup misses, and a missing lookup prints the key itself.
    for (const catalogue of [FA, EN]) {
      const singular = [...catalogue.keys()].filter((key) => key.endsWith('_one'))
      for (const key of singular) {
        expect(catalogue.has(key.replace(/_one$/, '_other')), `${key} has no _other`).toBe(true)
      }
      const plural = [...catalogue.keys()].filter((key) => key.endsWith('_other'))
      for (const key of plural) {
        expect(catalogue.has(key.replace(/_other$/, '_one')), `${key} has no _one`).toBe(true)
      }
    }
  })
})
