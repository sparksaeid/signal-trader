/**
 * The two controls that reported a safety state they did not hold.
 *
 * Both were `useState`. Arming live trading lit the panel amber, toasted "armed",
 * and left the next signal to trade or not trade exactly as it would have; the
 * kill switch did the same in the other direction, on the same screen, while the
 * dashboard's kill control -- which has always written to the server -- disagreed
 * with it.
 *
 * A control that is merely missing is a gap somebody notices. A control that
 * reports success it did not achieve is one they rely on.
 */

import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { SettingsScreen } from '@/features/settings/SettingsScreen'
import * as telegram from '@/shared/telegram'
import { SYSTEM, drawScreen } from '@/test/server'

/** Requests the screen made, and a server that answers with the new state. */
function captureFetch(status = 200) {
  vi.spyOn(telegram, 'initData').mockReturnValue('query_id=fake&hash=fake')
  const calls: { url: string; method: string; body: unknown }[] = []
  vi.spyOn(globalThis, 'fetch').mockImplementation((async (
    url: RequestInfo,
    init: RequestInit = {},
  ) => {
    const href = String(url)
    const method = init.method ?? 'GET'
    const body = init.body ? JSON.parse(String(init.body)) : null
    calls.push({ url: href, method, body })

    if (href.includes('/auth/')) {
      return new Response(JSON.stringify({ token: 't', expires_in: 900 }), { status: 200 })
    }
    // The list endpoints the settings tab also loads. Without these they were
    // answered with the system state -- an object where the screen expects an
    // array -- and a sheet this test does not care about crashed the screen it
    // does. A mock that answers every URL the same way is a mock that will do
    // this again for the next list.
    if (href.includes('/llm-providers')) {
      return new Response('[]', { status: 200, headers: { 'Content-Type': 'application/json' } })
    }
    if (status !== 200) {
      return new Response(
        JSON.stringify({ code: 'validation_error', message: 'برای این نصب غیرفعال است' }),
        { status, headers: { 'Content-Type': 'application/json' } },
      )
    }
    // Both endpoints answer with the whole system state, which is what lets the
    // panel and the dashboard badge agree without a second round trip.
    const next = {
      ...SYSTEM,
      live_trading_enabled: href.includes('/live-trading')
        ? Boolean(body?.armed)
        : SYSTEM.live_trading_enabled,
      kill_switch: href.includes('/kill-switch') ? Boolean(body?.engaged) : SYSTEM.kill_switch,
    }
    return new Response(JSON.stringify(next), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    })
  }) as typeof fetch)
  return calls
}

/** Press and hold past the ring's own duration, then release. */
async function hold(user: ReturnType<typeof userEvent.setup>, label: RegExp) {
  const button = screen.getAllByRole('button').find((node) => label.test(node.textContent ?? ''))
  expect(button, `no hold control matching ${label}`).toBeDefined()
  await user.pointer({ keys: '[MouseLeft>]', target: button as HTMLElement })
  // The control fires on a timer rather than on release, so the clock is what
  // has to advance -- not the pointer.
  await new Promise((resolve) => setTimeout(resolve, 900))
  await user.pointer({ keys: '[/MouseLeft]', target: button as HTMLElement })
}

afterEach(() => vi.restoreAllMocks())

describe('arming live trading', () => {
  it('writes to the server rather than to component state', async () => {
    const calls = captureFetch()
    const user = userEvent.setup()
    drawScreen(<SettingsScreen />)

    await hold(user, /مسلح کن/)

    await waitFor(() => {
      const armed = calls.find((call) => call.url.includes('/system/live-trading'))
      expect(armed, 'the hold must reach the server').toBeDefined()
      expect(armed?.method).toBe('POST')
      expect(armed?.body).toEqual({ armed: true })
    })
  })

  it('sends the state it wants, not a flip', async () => {
    // A toggle sent twice by a flaky connection lands in the opposite state to
    // the one the owner chose. On this setting that is the whole game.
    const calls = captureFetch()
    const user = userEvent.setup()
    drawScreen(<SettingsScreen />)

    await hold(user, /مسلح کن/)

    await waitFor(() => {
      const armed = calls.find((call) => call.url.includes('/system/live-trading'))
      expect(armed?.body).toHaveProperty('armed')
    })
  })

  it('does not claim it is armed when the server refuses', async () => {
    // The deployment can forbid live trading outright, and then arming is a
    // 422 -- which must not be reported as success.
    captureFetch(422)
    const user = userEvent.setup()
    drawScreen(<SettingsScreen />)

    await hold(user, /مسلح کن/)

    expect(await screen.findByText(/برای این نصب غیرفعال است/)).toBeInTheDocument()
  })
})

describe('the kill switch on the settings tab', () => {
  it('writes to the server, like the dashboard one always has', async () => {
    // Two controls for one persisted flag, and only one of them wrote to it.
    const calls = captureFetch()
    const user = userEvent.setup()
    drawScreen(<SettingsScreen />)

    await hold(user, /توقف|قطع/)

    await waitFor(() => {
      const killed = calls.find((call) => call.url.includes('/system/kill-switch'))
      expect(killed, 'the settings kill switch must reach the server').toBeDefined()
      expect(killed?.body).toEqual({ engaged: true })
    })
  })
})
