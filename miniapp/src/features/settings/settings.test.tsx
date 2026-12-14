/**
 * The settings that must actually be settable.
 *
 * The client cannot use scripts -- that is the fact this whole tab exists for.
 * So a rule that appears on screen as a sentence and nothing else is not a
 * setting they have; it is a setting they can read. Twice now that has been the
 * defect: the target shares could not express a four-rung ladder or an exact
 * number, and the eleven pre-trade gates could not be changed at all.
 *
 * These tests assert the property both failures shared -- **every row that names
 * a rule offers a control that changes it** -- rather than any particular
 * layout, so they survive the panels being redesigned again.
 */

import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  ACCOUNTS,
  ADMIN_ME,
  ADMIN_PLANS,
  ADMIN_USERS,
  CHANNELS,
  DIALOGS,
  NOTIFICATION_PREFS,
  PROFILES,
  READY,
  drawScreen,
} from '@/test/server'
import * as telegram from '@/shared/telegram'
import { SettingsScreen } from '@/features/settings/SettingsScreen'
import { gatesFrom } from '@/features/settings/gates'
import { MAX_TARGETS, MIN_SHARE } from '@/features/settings/shares'

// The sheet renders the whole profile, the ladder and the trailing editor on
// every test. Under the full suite's parallel load on Windows, an interactive
// save routinely takes longer than Vitest's five-second default; the assertions
// are unchanged, only the clock is.
vi.setConfig({ testTimeout: 20_000 })

function draw(overrides: Parameters<typeof drawScreen>[1] = {}) {
  // Through the real adapters with the server's answers cached: these tests are
  // about whether a rule offers a control, not about `fetch`.
  return drawScreen(<SettingsScreen />, overrides)
}

function captureFetch(status = 200) {
  // `ensureToken` reads `WebApp.initData` and refuses to send anything
  // without it, which is correct outside Telegram and is why these two tests
  // have to supply one. Everything past this point is the real client.
  vi.spyOn(telegram, 'initData').mockReturnValue('query_id=fake&hash=fake')

  const calls: { url: string; init: RequestInit }[] = []
  vi.spyOn(globalThis, 'fetch').mockImplementation((async (
    url: RequestInfo,
    init: RequestInit = {},
  ) => {
    const href = String(url)
    calls.push({ url: href, init })
    // The token round trip, which every request makes first.
    if (href.includes('/auth/')) {
      return new Response(JSON.stringify({ token: 't', expires_in: 900 }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    }
    // The readiness probe is a GET as well, and answering it with a profile
    // list crashes the panel that derives its rows from it.
    if (href.includes('/health/ready')) {
      return new Response(JSON.stringify(READY), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    }
    if (init.method === undefined || init.method === 'GET') {
      // Admin screens read their own lists; answering them with risk profiles
      // crashes the sheet and turns a real assertion into a false positive.
      const body = href.includes('/admin/users')
        ? ADMIN_USERS
        : href.includes('/admin/plans')
          ? ADMIN_PLANS
          : href.includes('/dialogs')
            ? DIALOGS
            : PROFILES
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    }
    // The server's real refusal envelope: `{code, message, ...}`. A bare
    // `{message}` is not one, and the client would fall back to the status
    // line -- which is exactly the sentence this test says must not appear.
    const refusal = { code: 'validation_error', message: 'خطای قانون' }
    // Answered per endpoint, because a mutation's response is written straight
    // into the query cache. Replying to the notifications PUT with a risk
    // profile left the cache holding an object with no `silenceable`, and the
    // sheet crashed rendering it -- a passing test with an unhandled TypeError
    // behind it, which is the shape of a false positive.
    const body = href.includes('/notifications') ? NOTIFICATION_PREFS : PROFILES[0]
    return new Response(JSON.stringify(status === 200 ? body : refusal), {
      status,
      headers: { 'Content-Type': 'application/json' },
    })
  }) as typeof fetch)
  return calls
}

/** Sheets portal to the body, so the dialog is the scope, not the screen. */
const panel = () => screen.getByRole('dialog')

async function open(rowLabel: RegExp, overrides: Parameters<typeof drawScreen>[1] = {}) {
  const user = userEvent.setup()
  draw(overrides)
  const row = screen.getAllByRole('button').find((node) => rowLabel.test(node.textContent ?? ''))
  expect(row, `no row matching ${rowLabel}`).toBeDefined()
  // Opening the sheet has no pointer-gesture semantics. `user.click` emits a
  // full pointer sequence and made this 40-test file cross Vitest's five-second
  // limit on Windows after the trailing editor was added; a direct click tests
  // the actual contract and keeps the suite deterministic.
  fireEvent.click(row as HTMLElement)
  await screen.findByRole('dialog')
  return user
}

/** One named risk row, so adding another setting never retargets a test. */
function gate(sheet: HTMLElement, key: string): HTMLElement {
  const row = sheet.querySelector<HTMLElement>(`[data-gate="${key}"]`)
  expect(row, `no gate row named ${key}`).not.toBeNull()
  return row as HTMLElement
}

function trailing(sheet: HTMLElement): HTMLElement {
  const row = sheet.querySelector<HTMLElement>('[data-setting="trailing"]')
  expect(row, 'no trailing settings').not.toBeNull()
  return row as HTMLElement
}

describe('the pre-trade gates', () => {
  it('give every rule a control, not a sentence', async () => {
    await open(/دروازه‌ها/)
    const sheet = panel()

    // Every rule is either a stepper (a pair of nudge buttons) or a choice (a
    // radio group); none may be text alone. The sheet now splits the rules:
    // the few day-to-day ones are visible, the rest are behind Advanced.
    const all = gatesFrom(PROFILES[0])
    const essential = all.filter((row) => row.spec.group !== 'advanced')
    const controls = (rows: HTMLElement[]) =>
      rows.filter(
        (row) =>
          within(row).queryAllByRole('button', { name: /زیاد کردن/ }).length > 0 ||
          within(row).queryAllByRole('radiogroup').length > 0,
      )

    const shown = [...sheet.querySelectorAll<HTMLElement>('[data-gate]')]
    expect(shown.length).toBe(essential.length)
    expect(controls(shown).length).toBe(essential.length)

    fireEvent.click(within(sheet).getByRole('button', { name: /پیشرفته/ }))
    await waitFor(() => {
      const expanded = [...sheet.querySelectorAll<HTMLElement>('[data-gate]')]
      expect(expanded.length).toBe(all.length)
      expect(controls(expanded).length).toBe(all.length)
    })
  })

  it('changes a number when the stepper is pressed', async () => {
    const user = await open(/دروازه‌ها/)
    const sheet = panel()
    const row = gate(sheet, 'maxOpen')

    // Whole steps, so one press is unambiguous.
    expect(within(row).getByText('۵')).toBeInTheDocument()

    await user.click(within(row).getByRole('button', { name: /زیاد کردن/ }))

    expect(within(row).getByText('۶')).toBeInTheDocument()
  })

  it('keeps the hard ceiling out of percent mode and expiry in Advanced', async () => {
    const user = await open(/دروازه‌ها/)
    const sheet = panel()

    // In percent mode the ceiling follows the risk per trade; a second row for
    // the same decision is the confusion this simplification removes.
    expect(sheet.querySelector('[data-gate="maxRisk"]')).toBeNull()

    fireEvent.click(within(sheet).getByRole('button', { name: /پیشرفته/ }))
    const expiry = gate(sheet, 'expiry')
    expect(within(expiry).getByText(/مهلت پر شدن سفارش ورود/)).toBeInTheDocument()
    expect(within(expiry).getByRole('radio', { name: /۱ ساعت/ })).toHaveAttribute(
      'aria-checked',
      'true',
    )

    // Switching to a fixed quantity makes the ceiling meaningful again.
    await user.click(within(gate(sheet, 'riskMode')).getByRole('radio', { name: /حجم ثابت/ }))
    await waitFor(() => expect(gate(sheet, 'maxRisk')).toBeInTheDocument())
    expect(within(gate(sheet, 'maxRisk')).getByText(/سقف سخت ریسک/)).toBeInTheDocument()
  })

  it('refuses to leave the range the risk engine allows', async () => {
    const user = await open(/دروازه‌ها/)
    const sheet = panel()
    // Max open positions has a floor of one, and pressing past it must stop
    // rather than wrap or go to zero -- a cap of zero would refuse every signal
    // for a reason nobody set.
    const row = gate(sheet, 'maxOpen')
    const decrease = within(row).getByRole('button', { name: /کم کردن/ })

    for (let i = 0; i < 8; i++) await user.click(decrease)

    expect(within(row).getByText('۱')).toBeInTheDocument()
    expect(decrease).toBeDisabled()
  })

  it('sizes the gates for a broker account and keeps the multi-target ladder', async () => {
    // The same sheet, the same profile row: what changes is the account the
    // channel routes to. A broker posture is lots and account leverage; the
    // ladder is still read because earlier targets are managed by the bot.
    const broker = [{ ...ACCOUNTS[0], exchange: 'mt5', label: 'mt5-demo' }]
    await open(/دروازه‌ها/, { accounts: broker })
    const sheet = panel()

    expect(within(sheet).getByText(/این حساب بروکر است/)).toBeInTheDocument()
    expect(within(sheet).getByText(/اهرم را بروکر/)).toBeInTheDocument()
    expect(within(sheet).getByText('فارکس محافظه‌کارانه')).toBeInTheDocument()
    expect(within(sheet).queryByText('تهاجمی')).toBeNull()
    expect(within(sheet).getByText('سهم هر هدف')).toBeInTheDocument()
    // Leverage is an account setting at a broker, not a per-trade rule.
    expect(sheet.querySelector('[data-gate="maxLeverage"]')).toBeNull()
    expect(sheet.querySelector('[data-gate="leverage"]')).toBeNull()
    expect(sheet.querySelector('[data-gate="leverageMode"]')).toBeNull()
  })

  it('keeps the daily loss and notional caps in Advanced for a broker', async () => {
    // The owner asked for the daily loss cap by name. It is a USD cap on an
    // MT5 account too, so it belongs in Advanced beside the stop-out count --
    // not hidden with the per-trade leverage rows a broker owns.
    const broker = [{ ...ACCOUNTS[0], exchange: 'mt5', label: 'mt5-demo' }]
    await open(/دروازه‌ها/, { accounts: broker })
    const sheet = panel()

    fireEvent.click(within(sheet).getByRole('button', { name: /پیشرفته/ }))
    await waitFor(() => {
      expect(sheet.querySelector('[data-gate="dailyLoss"]')).not.toBeNull()
      expect(sheet.querySelector('[data-gate="notionalCap"]')).not.toBeNull()
    })
  })
})

describe('adding a channel', () => {
  afterEach(() => vi.restoreAllMocks())

  it('filters the picker by name or username', async () => {
    captureFetch()
    const user = userEvent.setup()
    draw()
    const section = document.querySelector('#settings-channels') as HTMLElement
    fireEvent.click(within(section).getByRole('button', { name: /افزودن/ }))

    const sheet = await screen.findByRole('dialog')
    expect(within(sheet).getByText('Alpha Calls')).toBeInTheDocument()
    const search = within(sheet).getByLabelText('جستجو')

    await user.type(search, 'gold')
    expect(within(sheet).getByText('Gold Desk')).toBeInTheDocument()
    expect(within(sheet).queryByText('Alpha Calls')).toBeNull()

    await user.clear(search)
    await user.type(search, 'crypto_night')
    expect(within(sheet).getByText('Crypto Night')).toBeInTheDocument()
    expect(within(sheet).queryByText('Gold Desk')).toBeNull()

    await user.clear(search)
    await user.type(search, 'nothing-here')
    expect(within(sheet).getByText(/هیچ کانالی با/)).toBeInTheDocument()
  })
})

/**
 * Unfold the target-share editor inside an already-open gates sheet.
 *
 * The editor is six hundred pixels of sliders, locks and remove buttons, and it
 * used to sit open at all times in the middle of a sheet that already holds
 * eleven settings -- so everything below it was a scroll away from everything
 * above it. It is now behind a disclosure whose lid still draws the ladder, so
 * the distribution is visible without opening anything and only *changing* it
 * costs a tap.
 *
 * Every test below reaches for a control inside it, hence this step. Closed
 * means unmounted rather than hidden, which is also the point: a folded section
 * costs no DOM and no springs on the phone this runs on.
 */
async function openShares(user: ReturnType<typeof userEvent.setup>, sheet: HTMLElement) {
  await user.click(within(sheet).getByRole('button', { name: /سهم هر هدف/ }))
}

// Every test here opens the gates sheet and then the shares sheet, and the first
// also pays for loading them. Alone each takes a second or two; in a full run,
// or beside a running pytest, two of them crossed the default five seconds and
// failed as timeouts with every assertion true. The bound is for the block.
describe('the target shares', { timeout: 15_000 }, () => {
  it('describe a ladder of any length, not only three', async () => {
    const user = await open(/دروازه‌ها/)
    const sheet = panel()
    await openShares(user, sheet)

    const add = within(sheet).getByRole('button', { name: /افزودن هدف/ })
    await user.click(add)
    await user.click(add)

    expect(within(sheet).getAllByRole('slider')).toHaveLength(5)
    expect(within(sheet).getByText('۵ هدف')).toBeInTheDocument()
  })

  it('will not add past the point the legs stop being distinct', async () => {
    const user = await open(/دروازه‌ها/)
    const sheet = panel()
    await openShares(user, sheet)

    const add = within(sheet).getByRole('button', { name: /افزودن هدف/ })
    // Bounded loop, and more presses than the ceiling allows. `Button` marks
    // itself `aria-disabled` rather than `disabled` -- it stays focusable so a
    // screen reader can still find it and say why -- and drops its handler, so
    // the extra presses are the point of the test rather than a hang risk.
    for (let i = 0; i < MAX_TARGETS + 3; i++) await user.click(add)

    expect(within(sheet).getAllByRole('slider')).toHaveLength(MAX_TARGETS)
    expect(add).toHaveAttribute('aria-disabled', 'true')
  })

  it('holds the sum at a hundred through every move', async () => {
    const user = await open(/دروازه‌ها/)
    const sheet = panel()
    await openShares(user, sheet)

    const sum = () =>
      within(sheet)
        .getAllByRole('slider')
        .reduce((total, node) => total + Number((node as HTMLInputElement).value), 0)

    expect(sum()).toBe(100)
    await user.click(within(sheet).getByRole('button', { name: /افزودن هدف/ }))
    expect(sum()).toBe(100)
    await user.click(within(sheet).getByRole('button', { name: /^مساوی$/ }))
    expect(sum()).toBe(100)
    await user.click(within(sheet).getByRole('button', { name: /جلو-وزن/ }))
    expect(sum()).toBe(100)
  })

  it('keeps a locked share out of redistribution', async () => {
    const user = await open(/دروازه‌ها/)
    const sheet = panel()
    await openShares(user, sheet)

    const sliders = () => within(sheet).getAllByRole('slider') as HTMLInputElement[]
    await user.click(within(sheet).getAllByRole('button', { name: /قفل کردن این سهم/ })[1])

    const pinned = sliders()[1].value
    // Drag the first leg to its ceiling. The difference must come out of the
    // third, never out of the one that was locked. `fireEvent`, because a range
    // input is dragged rather than typed and userEvent has no gesture for it.
    const first = sliders()[0]
    fireEvent.change(first, { target: { value: first.max } })

    expect(sliders()[1].value).toBe(pinned)
    expect(sliders().reduce((sum, node) => sum + Number(node.value), 0)).toBe(100)
  })

  it('never lets a leg fall under the exchange minimum', async () => {
    const user = await open(/دروازه‌ها/)
    const sheet = panel()
    await openShares(user, sheet)

    const add = within(sheet).getByRole('button', { name: /افزودن هدف/ })
    for (let i = 0; i < MAX_TARGETS + 3; i++) await user.click(add)

    const values = (within(sheet).getAllByRole('slider') as HTMLInputElement[]).map((node) =>
      Number(node.value),
    )
    expect(Math.min(...values)).toBeGreaterThanOrEqual(MIN_SHARE)
  })
})

describe('saving the gates', () => {
  /**
   * The defect these two exist for.
   *
   * The Save button read:
   *
   *     onClick={() => { toast.success(...); onClose() }}
   *
   * It wrote nothing. An owner could raise a notional cap, be told it was
   * saved, close the sheet, and go on trading under the old cap -- with the
   * screen agreeing with them every time they reopened it, because the values
   * came from a local constant too.
   */

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('sends the change to the server instead of only saying it did', async () => {
    const calls = captureFetch()
    const user = await open(/دروازه‌ها/)
    const sheet = panel()
    const row = gate(sheet, 'maxOpen')

    await user.click(within(row).getByRole('button', { name: /زیاد کردن/ }))
    await user.click(within(sheet).getByRole('button', { name: /ذخیره/ }))

    const patch = await waitFor(() => {
      const found = calls.find((call) => call.init.method === 'PATCH')
      expect(found, 'Save must reach the server').toBeDefined()
      return found!
    })

    expect(patch.url).toContain('/api/v1/risk-profiles/1')
    // Only the gate that moved. Sending all eleven would revert anything
    // changed elsewhere since the sheet loaded.
    expect(JSON.parse(String(patch.init.body))).toEqual({ max_open_positions: 6 })
  })

  it('sends the no-target entry switch as a boolean', async () => {
    const calls = captureFetch()
    const user = await open(/دروازه‌ها/)
    const sheet = panel()

    fireEvent.click(within(sheet).getByRole('button', { name: /پیشرفته/ }))
    const row = gate(sheet, 'enterWithoutTarget')
    await user.click(within(row).getByRole('radio', { name: /^روشن$/ }))
    await user.click(within(sheet).getByRole('button', { name: /ذخیره/ }))

    const patch = await waitFor(() => {
      const found = calls.find((call) => call.init.method === 'PATCH')
      expect(found, 'Save must reach the server').toBeDefined()
      return found!
    })

    expect(JSON.parse(String(patch.init.body))).toEqual({ enter_without_target: true })
  })

  it('does not claim success when the server refuses', async () => {
    captureFetch(422)
    const user = await open(/دروازه‌ها/)
    const sheet = panel()
    const row = gate(sheet, 'maxOpen')

    await user.click(within(row).getByRole('button', { name: /زیاد کردن/ }))
    await user.click(within(sheet).getByRole('button', { name: /ذخیره/ }))

    // The server's own sentence, which names the rule it refused.
    expect(await screen.findByText(/خطای قانون/)).toBeInTheDocument()
    expect(screen.queryByText(/ذخیره شد/), 'a refused save must not report success').toBeNull()
  })
})

describe('the trailing-stop rules', () => {
  afterEach(() => vi.restoreAllMocks())

  it('offers off, TP1-to-entry, step and a custom row for every target', async () => {
    const user = await open(/دروازه‌ها/)
    const editor = trailing(panel())

    expect(within(editor).getByRole('radio', { name: /^خاموش$/ })).toBeInTheDocument()
    expect(within(editor).getByRole('radio', { name: /هدف ۱.*نقطه‌ی ورود/ })).toBeInTheDocument()
    expect(within(editor).getByRole('radio', { name: /^پلکانی$/ })).toBeInTheDocument()

    await user.click(within(editor).getByRole('radio', { name: /^دلخواه$/ }))

    const rows = editor.querySelectorAll('[data-trail-row]')
    expect(rows).toHaveLength(PROFILES[0].tp_count)
    expect(within(rows[2] as HTMLElement).getByRole('radio', { name: /هدف ۲/ })).toBeInTheDocument()
  })

  it('saves the step preset as explicit venue-side stop moves', async () => {
    const calls = captureFetch()
    const user = await open(/دروازه‌ها/)
    const sheet = panel()
    const editor = trailing(sheet)

    await user.click(within(editor).getByRole('radio', { name: /^پلکانی$/ }))
    const save = within(sheet).getByRole('button', { name: /^ذخیره$/ })
    await waitFor(() => expect(save).toBeEnabled())
    await user.click(save)

    const patch = await waitFor(() => {
      const found = calls.find((call) => call.init.method === 'PATCH')
      expect(found, 'the trailing preset must reach the profile').toBeDefined()
      return found!
    })
    expect(JSON.parse(String(patch.init.body))).toEqual({
      trailing_enabled: true,
      trailing_rules: [
        { index: 1, action: 'sl_to_entry' },
        { index: 2, action: 'sl_to_tp', tp_index: 1 },
        { index: 3, action: 'sl_to_tp', tp_index: 2 },
      ],
    })
  })

  it('loads and writes the channel profile rather than the owner default', async () => {
    const calls = captureFetch()
    const own = { ...CHANNELS[0], risk_profile_id: 7 }
    const ownProfile = {
      ...PROFILES[0],
      profile_id: 7,
      name: 'channel rules',
      is_default: false,
      risk_value: '2.5',
      max_risk_pct: '7.5',
      signal_expiration_minutes: 240,
      trailing_enabled: true,
      trailing_rules: [{ on: 'tp', index: 1, action: 'sl_to_entry' }],
    }
    const user = await open(new RegExp(own.title), {
      channels: [own, ...CHANNELS.slice(1)],
      profiles: [PROFILES[0], ownProfile],
    })

    await user.click(within(panel()).getByRole('button', { name: /دروازه‌های این کانال/ }))
    const sheet = await screen.findByRole('dialog', { name: own.title })
    fireEvent.click(within(sheet).getByRole('button', { name: /پیشرفته/ }))
    const risk = gate(sheet, 'riskPerTrade')
    const expiry = gate(sheet, 'expiry')
    const editor = trailing(sheet)

    expect(within(expiry).getByRole('radio', { name: /۴ ساعت/ })).toHaveAttribute(
      'aria-checked',
      'true',
    )
    expect(within(editor).getByRole('radio', { name: /هدف ۱.*نقطه‌ی ورود/ })).toHaveAttribute(
      'aria-checked',
      'true',
    )

    await user.click(within(risk).getByRole('button', { name: /زیاد کردن/ }))
    await user.click(within(expiry).getByRole('radio', { name: /۸ ساعت/ }))
    await user.click(within(editor).getByRole('radio', { name: /^پلکانی$/ }))
    await user.click(within(sheet).getByRole('button', { name: /^ذخیره$/ }))

    const patch = await waitFor(() => {
      const found = calls.find(
        (call) => call.init.method === 'PATCH' && call.url.includes('/risk-profiles/7'),
      )
      expect(found, 'the channel profile must be patched by its own id').toBeDefined()
      return found!
    })
    const body = JSON.parse(String(patch.init.body))
    expect(body.risk_value).toBe('2.6')
    expect(body.signal_expiration_minutes).toBe(480)
    expect(body.trailing_enabled).toBe(true)
    expect(body.trailing_rules).toHaveLength(3)
  })
})

describe('saving the target shares', () => {
  /**
   * The same defect as the gates sheet, in the sheet next to it, found after
   * that one was fixed. Its Save was:
   *
   *     onClick={() => { toast.success(...); onClose() }}
   *
   * and the sliders started from a module constant rather than from the
   * profile, so the lie was self-consistent: set 40/40/20, be told it saved,
   * reopen and read 40/35/25 -- which is what was really being traded.
   *
   * `tp_shares` was not on `RiskProfileUpdate` either, so there was nothing to
   * send even had the button tried.
   */

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('opens on the ladder the server holds, not on a constant', async () => {
    const user = await open(/دروازه‌ها/)
    const sheet = panel()
    await openShares(user, sheet)

    // The fixture profile is 50/30/20 and the component's placeholder is
    // 40/35/25, so these values can only come from the server.
    const sliders = within(sheet).getAllByRole('slider')
    expect(sliders).toHaveLength(3)
    expect(sliders.map((node) => Number((node as HTMLInputElement).value))).toEqual([50, 30, 20])
  })

  it('sends the ladder to the server instead of only saying it did', async () => {
    const calls = captureFetch()
    const user = await open(/دروازه‌ها/)
    const sheet = panel()
    await openShares(user, sheet)

    // Equalise is the one control that changes every share with a single tap,
    // so it does not depend on dragging a range input.
    await user.click(within(sheet).getByRole('button', { name: /مساوی/ }))
    await user.click(within(sheet).getByRole('button', { name: /^ذخیره/ }))

    const patch = await waitFor(() => {
      const found = calls.find((call) => call.init.method === 'PATCH')
      expect(found, 'Save must reach the server').toBeDefined()
      return found!
    })

    expect(patch.url).toContain('/api/v1/risk-profiles/1')
    const body = JSON.parse(String(patch.init.body))
    expect(Object.keys(body)).toEqual(['tp_shares'])
    expect(body.tp_shares.map(Number).reduce((a: number, b: number) => a + b, 0)).toBe(100)
  })

  it('does not claim success when the server refuses', async () => {
    captureFetch(422)
    const user = await open(/دروازه‌ها/)
    const sheet = panel()
    await openShares(user, sheet)

    await user.click(within(sheet).getByRole('button', { name: /مساوی/ }))
    await user.click(within(sheet).getByRole('button', { name: /^ذخیره/ }))

    expect(await screen.findByText(/خطای قانون/)).toBeInTheDocument()
    expect(screen.queryByText(/سهم اهداف ذخیره شد/)).toBeNull()
  })

  it('offers no more rungs than the database will accept', async () => {
    // `tp_count BETWEEN 1 AND 5`. The control allowed six while it saved
    // nothing, so the disagreement was free; once Save writes, a sixth rung is
    // a constraint violation after the owner has already built it.
    const user = await open(/دروازه‌ها/)
    const sheet = panel()
    await openShares(user, sheet)

    const add = within(sheet).getByRole('button', { name: /افزودن هدف/ })
    for (let i = 0; i < 6; i++) {
      if ((add as HTMLButtonElement).disabled) break
      await user.click(add)
    }

    expect(within(sheet).getAllByRole('slider').length).toBeLessThanOrEqual(5)
  })
})

describe('the notification switches', () => {
  /**
   * These were a `useState` over a local array. Turning one off changed a
   * boolean in a component: the notification still arrived, and the switch
   * still looked off next time the sheet opened.
   *
   * The list also offered to silence "position unprotected" and the kill
   * switch -- the two alerts that say money is at risk right now.
   */
  it('offers no switch for the alerts that say money is at risk', async () => {
    await open(/کدام رویدادها/)
    const sheet = panel()

    expect(within(sheet).getByText('هدف خورد')).toBeInTheDocument()
    // The server decides which of these exist, and it does not offer these two.
    expect(within(sheet).queryByText('پوزیشن بدون حفاظت')).toBeNull()
    expect(within(sheet).queryByText('کلید توقف')).toBeNull()
  })

  it('says why some alerts have no switch', async () => {
    // Without the sentence the list reads as incomplete rather than deliberate.
    await open(/کدام رویدادها/)
    expect(within(panel()).getByText(/همیشه فرستاده می‌شوند/)).toBeInTheDocument()
  })

  it('sends the change rather than only flipping a local boolean', async () => {
    const calls = captureFetch()
    const user = await open(/کدام رویدادها/)
    const sheet = panel()

    const switches = within(sheet).getAllByRole('switch')
    await user.click(switches[0])

    const put = await waitFor(() => {
      const found = calls.find((call) => call.init.method === 'PUT')
      expect(found, 'a switch must reach the server').toBeDefined()
      return found!
    })

    expect(put.url).toContain('/api/v1/notifications')
    // Muted, not wanted: the body carries what was switched off.
    expect(JSON.parse(String(put.init.body)).muted).toHaveLength(1)
  })
})

describe('the risk templates', () => {
  it('fill the form without saving anything', async () => {
    // The whole difference between a template and the two profile rows it
    // replaced. Those were named modes, and the name stopped being true the
    // moment a gate was edited; this is a button that proposes values.
    const calls = captureFetch()
    const user = await open(/دروازه‌ها/)
    const sheet = panel()

    await user.click(within(sheet).getByRole('button', { name: /تهاجمی/ }))

    // Aggressive sets max_leverage 25. Leverage is an Advanced row now.
    fireEvent.click(within(sheet).getByRole('button', { name: /پیشرفته/ }))
    expect(within(sheet).getByText('۲۵x')).toBeInTheDocument()
    expect(
      calls.some((call) => call.init.method === 'PATCH'),
      'nothing may be written',
    ).toBe(false)
  })

  it('leave the save button to do the writing', async () => {
    const calls = captureFetch()
    const user = await open(/دروازه‌ها/)
    const sheet = panel()

    await user.click(within(sheet).getByRole('button', { name: /تهاجمی/ }))
    await user.click(within(sheet).getByRole('button', { name: /^ذخیره$/ }))

    const patch = calls.find((call) => call.init.method === 'PATCH')
    expect(patch, 'save must send the template it filled in').toBeDefined()

    const body = JSON.parse(String(patch?.init.body))
    expect(body.max_leverage).toBe(25)
    expect(body.entry_mode).toBe('ladder')
    // The gate that was missing until the templates needed it. Ladder mode
    // without it places one order, which is what `first_only` does.
    expect(body.max_entries).toBe(3)
  })

  it('send only what the template actually changed', async () => {
    // `exclude_unset` on the server is the other half of this: a patch carrying
    // every gate would write the client's whole picture back and revert
    // anything altered since it loaded.
    const calls = captureFetch()
    const user = await open(/دروازه‌ها/)
    const sheet = panel()

    await user.click(within(sheet).getByRole('button', { name: /محافظه‌کارانه/ }))
    await user.click(within(sheet).getByRole('button', { name: /^ذخیره$/ }))

    const patch = calls.find((call) => call.init.method === 'PATCH')
    const body = JSON.parse(String(patch?.init.body))
    // The fixture profile is already `first_only` and `both`, so neither may
    // appear -- and `side_filter` is in the template, which is the point.
    expect(body).not.toHaveProperty('entry_mode')
    expect(body).not.toHaveProperty('side_filter')
    expect(body.max_leverage).toBe(10)
  })

  afterEach(() => vi.restoreAllMocks())
})

describe('paper mode', () => {
  /**
   * The client's instruction, twice: the owner chooses between the exchange's
   * demo and its live account, and paper is not offered. It survived the first
   * pass as a `Row` on the settings tab -- a toggle labelled «حالت کاغذی» with
   * "no order reaches a real exchange" under it, sitting directly beneath the
   * live-arming control, which is the worst possible place to raise the
   * question. It was also bound to `useState(true)` and wired to nothing, so it
   * moved, changed no setting, and told the owner their orders were simulated.
   *
   * The adapter stays in the code. What must not come back is the offer.
   */

  it('is not on the settings screen', async () => {
    draw()
    await screen.findAllByText(/آماده‌باش|بررسی/)

    expect(screen.queryByText(/حالت کاغذی/)).toBeNull()
    expect(screen.queryByText(/هیچ سفارشی به صرافی واقعی نمی‌رود/)).toBeNull()
  })

  it('has no copy left for a control that no longer exists', async () => {
    // A key with no caller is how a removed control comes back by accident:
    // the words are still there, so re-adding the row looks finished.
    const [en, fa] = await Promise.all([
      import('@/shared/i18n/locales/en.json'),
      import('@/shared/i18n/locales/fa.json'),
    ])
    for (const catalogue of [en.default, fa.default]) {
      expect(catalogue.settings).not.toHaveProperty('paper')
    }
  })
})

describe('the parallel switch', () => {
  afterEach(() => vi.restoreAllMocks())

  it('waits for Save instead of writing on the tap', async () => {
    // The client's reading of the sheet, and the right one: every rule here is
    // drafted until Save writes it. The switch saved on the tap once, which
    // made it the only control on the sheet that bypassed the button.
    //
    // fireEvent rather than userEvent, per the note on `open`: three pointer
    // sequences blow this file past the five-second limit on Windows.
    const calls = captureFetch()
    await open(/دروازه‌ها/)
    const sheet = panel()

    fireEvent.click(
      within(sheet)
        .getByText(/دوم باز/)
        .closest('button') as HTMLElement,
    )

    expect(
      calls.some((call) => call.init.method === 'PATCH'),
      'tapping the chip must not reach the server',
    ).toBe(false)

    fireEvent.click(within(sheet).getByRole('button', { name: /^ذخیره$/ }))

    const patch = await waitFor(
      () => {
        const found = calls.find(
          (call) => call.init.method === 'PATCH' && call.url.includes('/defaults'),
        )
        expect(found, 'Save must send the switch').toBeDefined()
        return found!
      },
      { timeout: 4000 },
    )
    expect(JSON.parse(String(patch.init.body)).allow_parallel_same_symbol).toBe(true)
  })
})

describe('the admin surface', () => {
  it('does not appear for a subscriber', () => {
    draw()

    expect(screen.queryByRole('button', { name: /مدیریت کاربران/ })).toBeNull()
  })

  it('lists users and grants a plan without touching SQL', async () => {
    const calls = captureFetch()
    draw({ me: ADMIN_ME })

    fireEvent.click(screen.getByRole('button', { name: /مدیریت کاربران/ }))
    const sheet = await screen.findByRole('dialog')

    expect(within(sheet).getByText('Sara')).toBeInTheDocument()
    fireEvent.click(within(sheet).getByText('Sara'))

    fireEvent.click(within(sheet).getByRole('button', { name: /فعال‌سازی/ }))

    const post = await waitFor(() => {
      const found = calls.find(
        (call) => call.url.includes('/admin/subscriptions') && call.init.method === 'POST',
      )
      expect(found, 'granting must reach the admin route').toBeDefined()
      return found!
    })

    expect(JSON.parse(String(post.init.body))).toMatchObject({
      owner_id: 2,
      plan_code: 'monthly',
      action: 'GRANT',
    })
  })
})
