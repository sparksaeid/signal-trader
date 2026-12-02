/**
 * Every screen, in English, checked for Persian that did not translate.
 *
 * This is the test the last session was missing. The language switch worked --
 * direction flipped, the nav translated -- and roughly five hundred lines of
 * Persian sat underneath it, because nothing rendered a screen in English and
 * looked. A switch that changes the chrome and leaves the content is worse than
 * no switch: it says the app has been translated when it has not.
 *
 * The assertion is deliberately blunt: **no Persian letter may appear anywhere
 * in an English render.** Not a heading, not a hint, not a badge. A blunt rule
 * is the only kind that survives someone adding a feature in Persian first,
 * which is how every one of these strings got there.
 *
 * Range and exceptions are both narrow on purpose:
 *
 * * The pattern matches Persian and Arabic *letters*, not the whole block. A
 *   `٪` or an Arabic comma is punctuation, and punctuation choices are made
 *   deliberately elsewhere -- flagging them here would train people to widen
 *   the allowlist, which is how a test like this dies.
 * * `فارسی` is allowed, once, on the language chip. A language names itself in
 *   its own language, or the person who needs it cannot find it.
 */

import { screen } from '@testing-library/react'
import { beforeEach, describe, expect, it } from 'vitest'

import { drawScreen } from '@/test/server'
import { DashboardScreen } from '@/features/dashboard/DashboardScreen'
import { PositionsScreen } from '@/features/positions/PositionsScreen'
import { ReportsScreen } from '@/features/reports/ReportsScreen'
import { SettingsScreen } from '@/features/settings/SettingsScreen'
import { SignalsScreen } from '@/features/signals/SignalsScreen'
import i18n from '@/shared/i18n'

/** Persian and Arabic letters. Not digits, not punctuation, not currency. */
const PERSIAN_LETTERS = /[ء-غف-يٰ-ۓ]/

/** A language names itself in its own language. */
const ALLOWED = new Set(['فارسی'])

const SCREENS: [string, React.ComponentType][] = [
  ['dashboard', DashboardScreen],
  ['trades', PositionsScreen],
  ['signals', SignalsScreen],
  ['reports', ReportsScreen],
  ['settings', SettingsScreen],
]

// `beforeEach`, not `beforeAll`: the shared setup resets the language after
// every test so no test can decide what the next one starts in, which means
// only the first case would have been in English -- and the other eight would
// have failed for a reason that has nothing to do with what they assert.
beforeEach(async () => {
  await i18n.changeLanguage('en')
})

/** Every run of text in the tree, with the elements that hold it. */
function persianText(root: HTMLElement): string[] {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
  const found: string[] = []
  let node = walker.nextNode()
  while (node) {
    const text = (node.textContent ?? '').trim()
    if (text && PERSIAN_LETTERS.test(text) && !ALLOWED.has(text)) found.push(text)
    node = walker.nextNode()
  }
  return found
}

describe('in English', () => {
  it.each(SCREENS)('%s has no Persian left in it', (name, Screen) => {
    const { container } = drawScreen(<Screen />)
    expect(persianText(container), `untranslated copy on the ${name} screen`).toEqual([])
  })

  it.each(SCREENS)('%s has no Persian in an attribute a reader hears', (name, Screen) => {
    // A screen reader reads `aria-label` and `title`, and a label left in the
    // other language is the same defect as visible text -- just harder to see.
    const { container } = drawScreen(<Screen />)
    const leaked: string[] = []
    for (const element of container.querySelectorAll('[aria-label], [title]')) {
      for (const attribute of ['aria-label', 'title']) {
        const value = element.getAttribute(attribute)
        if (value && PERSIAN_LETTERS.test(value)) leaked.push(`${attribute}="${value}"`)
      }
    }
    expect(leaked, `untranslated labels on the ${name} screen`).toEqual([])
  })

  it('renders the trades screen with English content, not just English chrome', () => {
    // A screen can pass the "no Persian" test by rendering nothing at all. This
    // one names copy that only exists if the screen really drew itself.
    drawScreen(<PositionsScreen />)
    expect(screen.getByText('If every stop is hit')).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: /Pending/ })).toBeInTheDocument()
  })

  it('counts in Latin digits', () => {
    // The digit rule mirrors: Persian counts get Persian digits, English counts
    // get Latin ones. A Persian numeral in an English sentence is the same
    // half-translation as a Persian word.
    const { container } = drawScreen(<SignalsScreen />)
    expect(container.textContent ?? '').not.toMatch(/[۰-۹]/)
  })
})
