/**
 * The two controls on this screen that reported success they had not achieved.
 *
 * `close(trade, fraction)` added the id to a client-side `closed` set, showed
 * an undo toast, and **made no request**: the row vanished from the list, the
 * owner was told the position had closed, and it stayed open on the exchange at
 * full size with its stop where it was. `onBreakEven` toasted that the stop had
 * moved to entry and did not move it.
 *
 * Both the endpoints and the mutations already existed -- `POST
 * /trades/{id}/close` and `POST /trades/{id}/stop`, `useClosePosition` and
 * `useMoveStop`, invalidation and all. Nothing called them.
 *
 * It is the same defect phase 7 found in the arm and the kill switch, and this
 * is the worse instance: those two failed safe, and a close button that does
 * not close fails toward a position nobody is watching.
 */

import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { PositionsScreen } from '@/features/positions/PositionsScreen'
import * as telegram from '@/shared/telegram'
import { TRADES, drawScreen } from '@/test/server'

/** Every request the screen makes, and a server that agrees to everything. */
function captureFetch() {
  vi.spyOn(telegram, 'initData').mockReturnValue('query_id=fake&hash=fake')
  const calls: { url: string; method: string; body: unknown }[] = []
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
    // The sheet loads the trade's detail as it opens. A mock that answered
    // every URL the same way gave it an object with no `orders`, and the
    // timeline threw -- which is the failure mode `arming.test.tsx` already
    // has a note about.
    if (init.method === undefined || init.method === 'GET') {
      return new Response(JSON.stringify(detailFor(TRADES.items[0])), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    }
    return new Response(JSON.stringify({ trade_id: 1, detail: 'ok' }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    })
  }) as typeof fetch)
  return calls
}

/** A trade summary widened into the detail shape the sheet reads. */
function detailFor(trade: (typeof TRADES)['items'][number]) {
  return {
    ...trade,
    bracket_mode: 'native',
    planned_notional_usd: '7000',
    funding_paid: '0',
    deny_reason: null,
    deny_details: null,
    risk_profile_snapshot: null,
    correlation_id: null,
    signal_id: null,
    legs: [],
    orders: [],
    fills: [],
  }
}

/** Open the sheet for the first open position. */
async function openFirstPosition(user: ReturnType<typeof userEvent.setup>) {
  const card = await screen.findByText(TRADES.items[0].symbol)
  await user.click(card)
}

afterEach(() => vi.restoreAllMocks())

describe('closing a position', () => {
  it('asks the server instead of hiding the row', async () => {
    const calls = captureFetch()
    const user = userEvent.setup()
    drawScreen(<PositionsScreen />)

    await openFirstPosition(user)
    await user.click(await screen.findByRole('button', { name: '۲۵%' }))

    const sent = await waitFor(() => {
      const found = calls.find((call) => call.url.includes('/close'))
      expect(found, 'closing must reach the server').toBeDefined()
      return found!
    })
    expect(sent.method).toBe('POST')
    expect(sent.url).toContain(`/api/v1/trades/${TRADES.items[0].trade_id}/close`)
    expect(sent.body).toEqual({ percent: '25' })
  })

  it('sends the percentage the owner actually chose', async () => {
    const calls = captureFetch()
    const user = userEvent.setup()
    drawScreen(<PositionsScreen />)

    await openFirstPosition(user)
    await user.click(await screen.findByRole('button', { name: '۵۰%' }))

    await waitFor(() =>
      expect(calls.find((call) => call.url.includes('/close'))?.body).toEqual({ percent: '50' }),
    )
  })

  it('does not claim the position closed when the server refuses', async () => {
    vi.spyOn(telegram, 'initData').mockReturnValue('query_id=fake&hash=fake')
    vi.spyOn(globalThis, 'fetch').mockImplementation((async (
      url: RequestInfo,
      init: RequestInit = {},
    ) => {
      if (String(url).includes('/auth/')) {
        return new Response(JSON.stringify({ token: 't', expires_in: 900 }), { status: 200 })
      }
      // Only the close is refused. The sheet still has to be able to open.
      if (init.method === undefined || init.method === 'GET') {
        return new Response(JSON.stringify(detailFor(TRADES.items[0])), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      }
      return new Response(JSON.stringify({ code: 'conflict', message: 'موقعیت دیگر باز نیست' }), {
        status: 409,
        headers: { 'Content-Type': 'application/json' },
      })
    }) as typeof fetch)
    const user = userEvent.setup()
    drawScreen(<PositionsScreen />)

    await openFirstPosition(user)
    await user.click(await screen.findByRole('button', { name: '۲۵%' }))

    // The venue's own sentence, and no success claim beside it.
    expect(await screen.findByText(/موقعیت دیگر باز نیست/)).toBeInTheDocument()
    expect(screen.queryByText(/بسته شد/)).toBeNull()
  })
})

describe('cancelling a resting entry', () => {
  it('cancels, and never sends a close for a position that does not exist', async () => {
    // The pending sheet's button called `/close`. An unfilled entry has no
    // position, the server refused with "already flat", and the order kept
    // resting at the venue. Found on the client's demo account, 2026-09-13.
    const calls = captureFetch()
    const user = userEvent.setup()
    drawScreen(<PositionsScreen />)

    const pending = TRADES.items.find((trade) => trade.status === 'pending')!
    await user.click(await screen.findByRole('tab', { name: /در انتظار/ }))
    await user.click(await screen.findByText(pending.symbol))
    await user.click(await screen.findByRole('button', { name: 'لغو سفارش' }))

    const sent = await waitFor(() => {
      const found = calls.find((call) => call.url.includes('/cancel'))
      expect(found, 'cancelling must reach the server').toBeDefined()
      return found!
    })
    expect(sent.method).toBe('POST')
    expect(sent.url).toContain(`/api/v1/trades/${pending.trade_id}/cancel`)
    expect(calls.some((call) => call.url.includes('/close'))).toBe(false)
  })
})

describe('moving the stop to break-even', () => {
  it('asks the server instead of only saying it did', async () => {
    const calls = captureFetch()
    const user = userEvent.setup()
    drawScreen(<PositionsScreen />)

    await openFirstPosition(user)
    await user.click(await screen.findByRole('button', { name: /حد ضرر را به/ }))

    const sent = await waitFor(() => {
      const found = calls.find((call) => call.url.includes('/stop'))
      expect(found, 'break-even must reach the server').toBeDefined()
      return found!
    })
    expect(sent.method).toBe('POST')
    // `break_even`, not a price: the server knows the average entry, and a
    // client computing it is computing from a number it was told before the
    // last partial fill changed it.
    expect(sent.body).toEqual({ price: undefined, break_even: true })
  })
})
