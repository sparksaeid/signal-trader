/**
 * The sheet behind a channel row.
 *
 * The client's verdict on what this replaced was blunt: three raw enum chips
 * (`monitoring` / `trading` / "inherit") with no hint of what any of them did,
 * no way to say which account a channel trades on, and no way to remove a
 * channel at all. Every test here is about one of those three.
 *
 * The fourth is the one that made the old sheet feel broken rather than merely
 * thin: tapping a chip did not move it. The sheet renders from the cached
 * channel list, so the selection only changed after the PATCH, the invalidation
 * and the refetch had all completed -- most of a second on a phone, during which
 * the control looks dead and the owner taps it again.
 */

import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClientProvider } from '@tanstack/react-query'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { ToastProvider } from '@/components/ui/Toast'
import { ChannelSheet } from '@/features/settings/Onboarding'
import * as telegram from '@/shared/telegram'
import { keys } from '@/shared/api/queries'
import { ACCOUNTS, CHANNELS, DEFAULTS, ENUMS, PROFILES, testClient } from '@/test/server'
import { enumKeys } from '@/shared/api/enums'
import type { Channel } from '@/shared/api/types'

/**
 * Requests the sheet actually made, in order.
 *
 * Stateful on purpose: a PATCH updates what the next GET returns. With a fixed
 * answer, `onSettled`'s refetch hands back the row as it was *before* the edit
 * and silently undoes the optimistic write -- so a test would be asserting
 * against a server that contradicts itself, and the control it is checking
 * would look broken for a reason the real server never produces.
 */
function captureFetch(status = 200) {
  vi.spyOn(telegram, 'initData').mockReturnValue('query_id=fake&hash=fake')
  const calls: { url: string; method: string; body: unknown }[] = []
  let rows: Channel[] = CHANNELS.map((row) => ({ ...row }))
  vi.spyOn(globalThis, 'fetch').mockImplementation((async (
    url: RequestInfo,
    init: RequestInit = {},
  ) => {
    const href = String(url)
    calls.push({
      url: href,
      method: init.method ?? 'GET',
      body: init.body ? JSON.parse(String(init.body)) : null,
    })
    if (href.includes('/auth/')) {
      return new Response(JSON.stringify({ token: 't', expires_in: 900 }), { status: 200 })
    }
    if (status !== 200) {
      return new Response(JSON.stringify({ code: 'validation_error', message: 'خطای قانون' }), {
        status,
        headers: { 'Content-Type': 'application/json' },
      })
    }
    // 204 has no body, which is what DELETE answers with.
    if (init.method === 'DELETE') return new Response(null, { status: 204 })
    const method = init.method ?? 'GET'
    const id = Number(/\/channels\/(\d+)/.exec(href)?.[1] ?? 0)

    if (href.includes('/risk-profile') && method === 'POST') {
      rows = rows.map((row) => (row.channel_id === id ? { ...row, risk_profile_id: 9 } : row))
      return new Response(JSON.stringify(PROFILES[0]), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    }
    if (method === 'PATCH') {
      const patch = init.body ? JSON.parse(String(init.body)) : {}
      rows = rows.map((row) => (row.channel_id === id ? { ...row, ...patch } : row))
    }
    // Shape matters: the sheet re-reads its row from the channel list, and a
    // GET of /channels answered with a single object rather than an array
    // leaves `rows.find` with nothing to search.
    const body = method === 'GET' ? rows : (rows.find((row) => row.channel_id === id) ?? rows[0])
    return new Response(JSON.stringify(body), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    })
  }) as typeof fetch)
  return calls
}

function draw(channel: Channel = CHANNELS[0]) {
  const client = testClient()
  // The sheet re-reads its row from the cache -- that is the fix for "close and
  // reopen to see the change" -- so the cache, not the prop, is what a test
  // varies.
  client.setQueryData(keys.channels, [channel, ...CHANNELS.slice(1)])
  client.setQueryData(keys.accounts, ACCOUNTS)
  client.setQueryData(keys.defaults, DEFAULTS)
  client.setQueryData(keys.profiles, PROFILES)
  client.setQueryData(enumKeys, ENUMS)

  const onEditGates = vi.fn()
  render(
    <QueryClientProvider client={client}>
      <ToastProvider>
        <ChannelSheet channel={channel} onClose={vi.fn()} onEditGates={onEditGates} />
      </ToastProvider>
    </QueryClientProvider>,
  )
  return { user: userEvent.setup(), client, onEditGates }
}

const sheet = () => screen.getByRole('dialog')

afterEach(() => vi.restoreAllMocks())

describe('where a channel trades', () => {
  it('shows the account the mode resolves to, not just the mode', () => {
    // The whole content of "monitoring" is *which demo account*. The old sheet
    // showed the word and nothing else, so the question the screen exists to
    // answer was unanswerable from it.
    draw()
    expect(within(sheet()).getAllByText(/bingx-testnet/)[0]).toBeInTheDocument()
  })

  it('does not offer mode as a control here', () => {
    // **Deliberately absent.** Mode and account were editable here *and* inside
    // the gates, which made this sheet a second place to set them: a channel
    // could be switched to trading here while its rules still came from the
    // defaults, and two screens each told the owner half of one answer. Mode,
    // account, the eleven gates and the ladder are one set of settings now. A
    // channel either follows the owner's or has its own, and either way they
    // are edited in one place.
    draw()
    const radios = within(sheet()).getAllByRole('radio')
    const names = radios.map((node) => node.getAttribute('aria-label') ?? node.textContent ?? '')
    expect(
      names.some((name) => /پیروی از پیش‌فرض/.test(name)),
      'the rules switch stays',
    ).toBe(true)
    expect(
      names.some((name) => /^حالت پایش$|^حالت معامله$/.test(name.trim())),
      'no mode control in this sheet',
    ).toBe(false)
  })

  it('still says where the channel actually sends its trades', () => {
    // Removing the control must not remove the answer. This is the question
    // somebody opens the sheet with, and it is reported rather than set.
    draw()
    expect(within(sheet()).getAllByText(/bingx-testnet/)[0]).toBeInTheDocument()
  })
})

describe('whose rules a channel follows', () => {
  it('starts on the defaults when it has no profile of its own', () => {
    draw()
    const follow = within(sheet()).getByRole('radio', { name: /پیروی از پیش‌فرض/ })
    expect(follow).toHaveAttribute('aria-checked', 'true')
  })

  it('asks the server to clone the rules when its own are chosen', async () => {
    const calls = captureFetch()
    const { user } = draw()

    await user.click(within(sheet()).getByRole('radio', { name: /تنظیمات جداگانه/ }))

    await waitFor(() => {
      const detach = calls.find((call) => call.url.includes('/risk-profile'))
      expect(detach, 'its own settings must be cloned from what it was doing').toBeDefined()
      expect(detach?.method).toBe('POST')
    })
  })

  it('opens its own gates rather than the defaults', async () => {
    const own = { ...CHANNELS[0], risk_profile_id: 7 }
    const { user, onEditGates } = draw(own)

    await user.click(within(sheet()).getByRole('button', { name: /دروازه‌های این کانال/ }))

    // The channel's id travels too: the gates sheet edits that channel's
    // mode and account as well as its rules.
    expect(onEditGates).toHaveBeenCalledWith(7, own.title, own.channel_id)
  })

  it('goes back to the defaults without discarding what it had', async () => {
    // The row is left behind on the server on purpose, so this sends only the
    // detach -- a delete here would lose the settings on a mis-tap.
    const calls = captureFetch()
    const { user } = draw({ ...CHANNELS[0], risk_profile_id: 7 })

    await user.click(within(sheet()).getByRole('radio', { name: /پیروی از پیش‌فرض/ }))

    await waitFor(() => {
      const patch = calls.find((call) => call.method === 'PATCH')
      expect(patch?.body).toMatchObject({ risk_profile_id: null })
    })
    expect(calls.some((call) => call.method === 'DELETE')).toBe(false)
  })
})

describe('removing a channel', () => {
  it('does not delete on the first tap', async () => {
    const calls = captureFetch()
    const { user } = draw()

    await user.click(within(sheet()).getByRole('button', { name: /حذف کانال/ }))

    expect(
      calls.some((call) => call.method === 'DELETE'),
      'one tap must not delete',
    ).toBe(false)
    // And it says what survives, because positions already open are not this
    // button's to close.
    expect(within(sheet()).getByText(/بسته نمی/)).toBeInTheDocument()
  })

  it('deletes on the second, and names the channel in the question', async () => {
    const calls = captureFetch()
    const { user } = draw()

    await user.click(within(sheet()).getByRole('button', { name: /حذف کانال/ }))
    expect(within(sheet()).getAllByText(new RegExp(CHANNELS[0].title)).length).toBeGreaterThan(0)

    await user.click(within(sheet()).getByRole('button', { name: /بله/ }))

    await waitFor(() => {
      const gone = calls.find((call) => call.method === 'DELETE')
      expect(gone?.url).toContain(`/channels/${CHANNELS[0].channel_id}`)
    })
  })

  it('can be backed out of', async () => {
    const calls = captureFetch()
    const { user } = draw()

    await user.click(within(sheet()).getByRole('button', { name: /حذف کانال/ }))
    await user.click(within(sheet()).getByRole('button', { name: /انصراف/ }))

    expect(within(sheet()).getByRole('button', { name: /حذف کانال/ })).toBeInTheDocument()
    expect(calls.some((call) => call.method === 'DELETE')).toBe(false)
  })
})
