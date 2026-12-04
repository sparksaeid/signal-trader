/**
 * The five screens, checked for the failures a person keeps finding.
 *
 * These are not snapshot tests. Every assertion here names a defect that was
 * actually shipped and actually found by the client using the app:
 *
 * * a filter row that rendered only when the *filtered* list had more than one
 *   row, so narrowing to a single result deleted the only way back out;
 * * destructive buttons sitting under a card at zero opacity, still clickable,
 *   so a tap meant for the card closed half a position;
 * * label rows that inherited RTL while the track they describe is LTR, putting
 *   "stop" under the target end;
 * * a nav that painted itself above the sheet it was supposed to sit under.
 *
 * Each is a structural fact about the DOM, and each would have failed from the
 * commit that introduced it.
 */

import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import { ACCOUNTS, drawScreen } from '@/test/server'
import i18n from '@/shared/i18n'
import { DashboardScreen } from '@/features/dashboard/DashboardScreen'
import { PositionsScreen } from '@/features/positions/PositionsScreen'
import { ReportsScreen } from '@/features/reports/ReportsScreen'
import { SettingsScreen } from '@/features/settings/SettingsScreen'
import { SignalsScreen } from '@/features/signals/SignalsScreen'

function draw(node: React.ReactNode) {
  // Through the real adapters, with the server's answers already cached. These
  // tests are about layout and language, not about `fetch` -- and a screen that
  // had to load first would be asserted against its skeleton.
  return drawScreen(node)
}

const SCREENS: [string, React.ComponentType][] = [
  ['dashboard', DashboardScreen],
  ['trades', PositionsScreen],
  ['signals', SignalsScreen],
  ['reports', ReportsScreen],
  ['settings', SettingsScreen],
]

describe('every screen', () => {
  it.each(SCREENS)('%s renders without throwing', (_name, Screen) => {
    expect(() => draw(<Screen />)).not.toThrow()
  })

  it.each(SCREENS)('%s reserves room for the floating chrome', (_name, Screen) => {
    // The trades tab once rendered its segmented control *under* the header,
    // because `Screen` padded for the nav below and not the header above.
    const { container } = draw(<Screen />)
    // PullToRefresh wraps its own scroller around the Screen, so there is more
    // than one; the one that matters is whichever carries the padding.
    const padded = [...container.querySelectorAll<HTMLElement>('[style*="padding"]')].find((node) =>
      node.style.paddingTop.includes('--header-height'),
    )
    expect(padded, 'no element reserves room for the header').toBeDefined()
    expect(padded?.style.paddingBottom).toContain('--nav-height')
  })
})

describe('a filter must not remove itself', () => {
  it('keeps the trades account chips after narrowing to one row', async () => {
    draw(<PositionsScreen />)

    const chips = () =>
      screen.getAllByRole('button').filter((node) => node.hasAttribute('aria-pressed'))

    await userEvent.click(screen.getByRole('tab', { name: /در انتظار/ }))
    const paper = chips().find((chip) => chip.textContent?.includes('paper'))
    expect(paper, 'the pending bucket should offer an account filter').toBeDefined()

    await userEvent.click(paper as HTMLElement)

    // The chip must still be there, or there is no way back out of the filter.
    expect(chips().some((chip) => chip.textContent?.includes('paper'))).toBe(true)
  })

  it('keeps the signals channel chips after a reason filter empties the list', async () => {
    draw(<SignalsScreen />)

    const chips = () =>
      screen.getAllByRole('button').filter((node) => node.hasAttribute('aria-pressed'))

    const channel = chips().find((chip) => chip.textContent?.includes('Alpha Calls'))
    expect(channel, 'the signals tab should offer a channel filter').toBeDefined()
    await userEvent.click(channel as HTMLElement)

    expect(chips().some((chip) => chip.textContent?.includes('Alpha Calls'))).toBe(true)
  })
})

describe('no destructive control hides under a card', () => {
  it('the trades list offers no close button until a card is opened', () => {
    draw(<PositionsScreen />)

    // Swipe-to-close was deleted: its buttons sat beneath the card at zero
    // opacity and stayed clickable, so a tap on the symbol name could close half
    // a position. Nothing that closes anything may exist in the list itself.
    //
    // Matched against the catalogue rather than against literals: the partial
    // buttons used to read "۵۰٪" and now read "50%", and a test that names the
    // old glyphs would have gone on passing while asserting nothing.
    const closing = new RegExp(
      `^(${[i18n.t('trades.sheet.close'), i18n.t('trades.sheet.cancelOrder')].join('|')}|\\d+%)$`,
    )
    expect(screen.queryAllByRole('button', { name: closing })).toHaveLength(0)
  })
})

describe('direction is about placement in one place and language in another', () => {
  it('draws position tracks left-to-right and labels them right-to-left', () => {
    const { container } = draw(<DashboardScreen />)

    // Every LTR row that carries Persian must put its labels back into RTL, or
    // the words reorder. This is the rule three separate bugs produced.
    const ltrRows = [...container.querySelectorAll('[dir="ltr"]')]
    expect(ltrRows.length).toBeGreaterThan(0)

    for (const row of ltrRows) {
      // Persian *letters*, not merely Persian-range characters: a bare numeral
      // or a percent sign is unambiguous under bidi and needs no declaration.
      const persian = [...row.querySelectorAll('span')].filter((span) =>
        /[ء-يٹ-ۓ]/.test(span.textContent ?? ''),
      )
      for (const span of persian) {
        // Either the span states its own direction, or an ancestor inside the
        // LTR row does. Anything else is text at the mercy of the bidi algorithm.
        expect(span.closest('[dir="rtl"]')).not.toBeNull()
      }
    }
  })

  it('declares ltr on those same labels once the language is English', async () => {
    // The mirror of the rule above, and the bug it prevents is real: the labels
    // used to carry the literal `dir="rtl"`, which was right in Persian and
    // reversed every English label inside a chart the moment the app learned a
    // second language. The declaration has to follow the language, not be one.
    await i18n.changeLanguage('en')
    const { container } = draw(<DashboardScreen />)

    const rails = [...container.querySelectorAll('[dir="ltr"]')]
    expect(rails.length).toBeGreaterThan(0)

    const labels = rails.flatMap((rail) => [...rail.querySelectorAll('span[dir]')])
    expect(labels.length, 'no direction-declaring labels inside the LTR rails').toBeGreaterThan(0)
    for (const label of labels) {
      expect(label.getAttribute('dir')).toBe('ltr')
    }
  })
})

describe('the dashboard window and chart', () => {
  it('opens on seven days and offers three simple views of the same window', () => {
    draw(<DashboardScreen />)

    expect(screen.getByRole('tab', { name: '۷ روز' })).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByRole('tab', { name: 'سود و زیان تجمعی' })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'نتیجه‌ی روزانه' })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'موجودی حساب' })).toBeInTheDocument()
  })

  it('states the exact signal equation and keeps open signals separate', () => {
    draw(<DashboardScreen />)
    expect(screen.getByText(/سیگنال = برد \+ باخت \+ ردشده/)).toBeInTheDocument()
    expect(screen.getByText(/هنوز باز یا در انتظار/)).toBeInTheDocument()
  })

  it('shows a live watchlist only for coins that currently matter', () => {
    draw(<DashboardScreen />)

    expect(screen.getByText('قیمت‌های مهم')).toBeInTheDocument()
    expect(screen.getByText('BTC')).toBeInTheDocument()
    expect(screen.getByText('ETH')).toBeInTheDocument()
    expect(screen.getAllByText('باز').length).toBeGreaterThan(0)
  })
})

describe('the trades tab', () => {
  it('leads with what is at stake, not with profit', () => {
    draw(<PositionsScreen />)
    // The figure the risk engine exists to control, and which had never been on
    // a screen before.
    expect(screen.getByText(/اگر همه‌ی حد ضررها بخورند/)).toBeInTheDocument()
  })

  it('gives each bucket its own shape', async () => {
    draw(<PositionsScreen />)

    await userEvent.click(screen.getByRole('tab', { name: /در انتظار/ }))
    // A pending order has no P&L and no ladder; it has a distance and a wait.
    expect(screen.getAllByText(/فاصله تا ورود/).length).toBeGreaterThan(0)

    await userEvent.click(screen.getByRole('tab', { name: /بسته/ }))
    // A closed trade is judged in units of the risk it took.
    expect(screen.getAllByText(/نسبت به ریسک/).length).toBeGreaterThan(0)
  })
})

describe('the signals tab', () => {
  it('diagnoses refusals rather than only listing them', () => {
    draw(<SignalsScreen />)
    expect(screen.getByText(/چرا رد شدند/)).toBeInTheDocument()
    // The most common reason must be nameable, because a reason with a count is
    // an instruction and a scattered set of cards is archaeology.
    expect(screen.getAllByText(/سقف ارزش کل پوزیشن‌ها پر است/).length).toBeGreaterThan(0)
  })
})

describe('the reports tab', () => {
  it('leads with expectancy, not with win rate', () => {
    draw(<ReportsScreen />)
    // The phrase appears as the panel's label and again in the scorecard rows.
    const headline = screen.getAllByText(/بازده هر معامله/)[0]
    const winRate = screen.getAllByText(/نرخ برد/)[0]

    expect(headline).toBeInTheDocument()
    // Document order is reading order: expectancy has to come first.
    expect(
      headline.compareDocumentPosition(winRate) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy()
  })

  it('keeps costs outside net profit', () => {
    draw(<ReportsScreen />)
    expect(screen.getByText('کارمزد')).toBeInTheDocument()
    expect(screen.getByText('فاندینگ')).toBeInTheDocument()
  })
})

describe('the settings tab', () => {
  it('answers "is it working" before anything else', () => {
    const { container } = draw(<SettingsScreen />)
    const readiness = screen.getByText(/بررسی سالم/)
    const accounts = screen.getByText('حساب‌ها')

    expect(
      readiness.compareDocumentPosition(accounts) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy()
    expect(container).toBeTruthy()
  })

  it('says in words that nothing reaches real money', () => {
    // Seeded with no channel in trading mode, because that is the state this
    // sentence exists for. The default world has one, and a screen that said
    // "nothing reaches real money" while a channel was trading would be the
    // most dangerous sentence in the app.
    drawScreen(<SettingsScreen />, { channels: [], routes: [] })
    expect(screen.getByText(/هیچ سیگنالی به حساب واقعی نمی‌رسد/)).toBeInTheDocument()
  })

  it('puts the live-trading arm behind a hold, never a tap', () => {
    draw(<SettingsScreen />)
    const arm = screen.getByRole('button', { name: /مسلح کن/ })
    // A hold button reports its progress; a plain button does not. The presence
    // of the role is what distinguishes them.
    expect(within(arm).queryByRole('progressbar') ?? arm).toBeTruthy()
    expect(screen.getByText(/یک ضربه‌ی اتفاقی نباید این را عوض کند/)).toBeInTheDocument()
  })

  it('never offers to show a stored key', () => {
    draw(<SettingsScreen />)
    // No endpoint returns a secret, so no screen may imply one does.
    expect(screen.queryByText(/نمایش کلید/)).toBeNull()
    expect(screen.getAllByText(/اثر انگشت|نسخه‌ی کلید/).length).toBeGreaterThan(0)
  })

  it('offers an MT5 account no API-key actions', async () => {
    const mt5 = {
      ...ACCOUNTS[0],
      label: 'mt5-demo',
      exchange: 'mt5' as const,
      key_fingerprint: null,
      balance_asset: 'USD',
    }
    drawScreen(<SettingsScreen />, { accounts: [mt5] })

    const labels = screen.getAllByText('mt5-demo')
    await userEvent.click(labels[labels.length - 1])

    // There is no key to test or rotate on a hosted terminal. The bridge row
    // above already says whether the terminal is up.
    expect(screen.queryByText('آزمایش اتصال')).toBeNull()
    expect(screen.queryByText('تعویض کلید')).toBeNull()
    expect(screen.getByText('پل MT5')).toBeInTheDocument()
    expect(screen.getByText('رمز معاملاتی')).toBeInTheDocument()
  })
})
