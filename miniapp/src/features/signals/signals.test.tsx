/**
 * The screen that answers "why didn't it trade?", and the two ways it lied.
 *
 * **It said the geometry was invalid when nothing had been read.** A message the
 * model never saw is stored with a reject code and no numbers at all -- no
 * entry, no stop, no targets. The card drew `SignalGeometry` anyway, which was
 * handed three zeroes, concluded correctly that there is no shape in them, and
 * printed "this signal's geometry is not valid". So a provider outage reported
 * itself, on every card, as the owner's signals being malformed. The reason was
 * on the wire the whole time as `reject_reason` and the adapter dropped it.
 *
 * **It stopped updating after the first render.** Every `useMemo` on the screen
 * had an empty or incomplete dependency array, so the list, the counts and the
 * diagnosis were pinned to whatever had arrived before the first paint. The
 * socket delivered, the query refetched, and the screen threw the result away --
 * which is why a new signal appeared only after the Mini App was closed and
 * reopened, while the header said "live, synced just now" and meant it.
 */

import { screen, waitFor, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { SignalsScreen } from '@/features/signals/SignalsScreen'
import { keys } from '@/shared/api/queries'
import { SIGNALS, drawScreen, signalFixture } from '@/test/server'

/** A message the model never read: a code, and not one number anywhere. */
function unread(overrides = {}) {
  return signalFixture({
    signal_id: 99,
    symbol: null,
    symbol_raw: 'DOGE',
    side: null,
    stop_loss: null,
    targets: [],
    parser: 'regex',
    confidence: '0',
    reject_reason: 'llm_unavailable',
    outcomes: [],
    ...overrides,
  })
}

describe('a message that was never read', () => {
  it('says why, instead of blaming the signal for it', async () => {
    drawScreen(<SignalsScreen />, { signals: { items: [unread()], next_cursor: null } })

    // Twice, and both are wanted: once as the grouped diagnosis at the top of
    // the screen, once on the card itself.
    expect(await screen.findAllByText(/هیچ‌کدام از مدل‌ها در دسترس نبودند/)).toHaveLength(2)
    expect(
      screen.queryByText(/هندسه/),
      'the chart must not speak for a parse that never ran',
    ).toBeNull()
  })

  it('tells the owner it is not their message that needs fixing', async () => {
    drawScreen(<SignalsScreen />, { signals: { items: [unread()], next_cursor: null } })

    // The `bot` half of the enum. Getting this wrong sends the owner to edit a
    // message that is already correct.
    expect(await screen.findByText(/اشکال از سیگنال شما نیست/)).toBeInTheDocument()
    expect(screen.getByText('خوانده نشد')).toBeInTheDocument()
  })

  it('does not call a signal unread when it was read and found contradictory', async () => {
    /** Two different facts, and one word for both would send the owner to the
     *  Models screen to fix a stop that is on the wrong side. */
    drawScreen(<SignalsScreen />, {
      signals: {
        items: [unread({ signal_id: 97, reject_reason: 'stop_wrong_side', parser: 'llm' })],
        next_cursor: null,
      },
    })

    expect(await screen.findByText('قابل معامله نبود')).toBeInTheDocument()
    expect(screen.queryByText('خوانده نشد')).toBeNull()
    expect(screen.queryByText(/اشکال از سیگنال شما نیست/)).toBeNull()
  })

  it('does not offer a dry run of numbers it does not have', async () => {
    drawScreen(<SignalsScreen />, { signals: { items: [unread()], next_cursor: null } })

    await screen.findByText('خوانده نشد')
    expect(screen.queryByRole('button', { name: /شبیه‌سازی/ })).toBeNull()
  })

  it('counts it in the diagnosis rather than leaving the panel blank', async () => {
    /** A week of outage produced forty cards and nothing to group by. */
    drawScreen(<SignalsScreen />, {
      signals: { items: [unread(), unread({ signal_id: 98 })], next_cursor: null },
    })

    const reasons = await screen.findAllByText(/هیچ‌کدام از مدل‌ها در دسترس نبودند/)
    // Once in the diagnosis panel, once per card.
    expect(reasons.length).toBeGreaterThanOrEqual(3)
  })
})

describe('a signal that was read', () => {
  it('still draws its geometry', async () => {
    drawScreen(<SignalsScreen />, {
      signals: { items: [signalFixture()], next_cursor: null },
    })

    // A 70000 long with a 68000 stop and targets above it: real numbers, real
    // shape, and no complaint about it. One fixture rather than the default
    // three, because one of those three is a *short* carrying long numbers --
    // deliberately invalid, and the card is right to say so.
    expect(await screen.findByText('BTC/USDT:USDT')).toBeInTheDocument()
    expect(screen.queryByText(/هندسه/)).toBeNull()
    expect(screen.queryByText('خوانده نشد')).toBeNull()
  })

  it('names a market entry instead of calling its intentionally absent price invalid', async () => {
    drawScreen(<SignalsScreen />, {
      signals: {
        items: [
          signalFixture({
            entry_type: 'market',
            targets: signalFixture().targets.filter((target) => target.kind !== 'entry'),
          }),
        ],
        next_cursor: null,
      },
    })

    expect(await screen.findByText(/ورود بازار/)).toBeInTheDocument()
    expect(screen.queryByText(/هندسه/)).toBeNull()
    expect(screen.queryByRole('button', { name: /شبیه‌سازی/ })).toBeNull()
  })

  it('shows requested leverage separately from the capped value that was applied', async () => {
    drawScreen(<SignalsScreen />, {
      signals: {
        items: [
          signalFixture({
            leverage_hint: 50,
            outcomes: [
              {
                ...signalFixture().outcomes[0],
                status: 'pending',
                applied_leverage: 10,
              },
            ],
          }),
        ],
        next_cursor: null,
      },
    })

    expect(await screen.findByText('سیگنال 50x')).toBeInTheDocument()
    expect(screen.getByText('اعمال‌شده: 10x')).toBeInTheDocument()
  })
})

describe('staying in sync', () => {
  it('shows a signal that arrives while the screen is open', async () => {
    const { client } = drawScreen(<SignalsScreen />)
    await screen.findByText('BTC/USDT:USDT')
    expect(screen.queryByText('DOGE/USDT:USDT')).toBeNull()

    // What the socket does on `signal.parsed`: invalidate, refetch, new data in
    // the cache. No remount, which is the point -- a remount is what the owner
    // was doing by hand, by closing the Mini App and opening it again.
    client.setQueryData(keys.signals, {
      items: [signalFixture({ signal_id: 4, symbol: 'DOGE/USDT:USDT' }), ...SIGNALS.items],
      next_cursor: null,
    })

    expect(await screen.findByText('DOGE/USDT:USDT')).toBeInTheDocument()
  })

  it('moves the counts with it', async () => {
    const { client } = drawScreen(<SignalsScreen />, {
      signals: { items: [signalFixture()], next_cursor: null },
    })
    await screen.findByText('BTC/USDT:USDT')

    client.setQueryData(keys.signals, {
      items: [signalFixture(), signalFixture({ signal_id: 5, symbol: 'XRP/USDT:USDT' })],
      next_cursor: null,
    })

    // Two analysed, not the one the first render happened to see.
    await waitFor(() => expect(screen.getByText(/۲ پیام/)).toBeInTheDocument())
  })

  it('keeps the channel filter offering channels that have since appeared', async () => {
    /** `channels` was memoised on `[]`, so a channel whose first signal landed
     *  after the first paint could never be filtered to. */
    const { client } = drawScreen(<SignalsScreen />, {
      signals: { items: [signalFixture()], next_cursor: null },
    })
    await screen.findByText('BTC/USDT:USDT')

    client.setQueryData(keys.signals, {
      items: [
        signalFixture(),
        signalFixture({ signal_id: 6, channel_id: 9, channel_title: 'Late Channel' }),
      ],
      next_cursor: null,
    })

    await waitFor(() => {
      const chips = screen.getAllByRole('button')
      expect(chips.some((node) => within(node).queryByText('Late Channel'))).toBe(true)
    })
  })
})
