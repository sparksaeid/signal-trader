/**
 * The conversion from server shapes to what a card renders.
 *
 * Worth its own tests because it is where two decisions get enforced that the
 * screen would otherwise have to remember in six places: that a P&L is never
 * computed here, and that a mark the socket has not sent recently is not
 * invented.
 */

import { describe, expect, it } from 'vitest'

import type { Price } from '@/app/prices'
import { adaptTrade, adaptTrades, buildTimeline, minutesSince } from '@/features/positions/adapt'
import type { Order, TradeDetail, TradeSummary } from '@/shared/api/types'

function summary(overrides: Partial<TradeSummary> = {}): TradeSummary {
  return {
    trade_id: 1,
    account_id: 1,
    account_label: 'bingx-testnet',
    entry_seq: 1,
    channel_id: 2,
    channel_title: 'سیگنال های تستی',
    symbol: 'BTC/USDT:USDT',
    side: 'long',
    status: 'open',
    mode: 'live',
    leverage: 5,
    planned_qty: '0.1',
    planned_risk_usd: '20',
    filled_qty: '0.1',
    closed_qty: '0',
    avg_entry: '70000',
    sl_price: '68000',
    initial_sl_price: '68000',
    sl_confirmed: true,
    realized_pnl: '0',
    fees_paid: '1.2',
    exit_reason: null,
    targets_done: 1,
    targets_total: 3,
    targets: [
      { price: '72000', filled: true },
      { price: '73000', filled: false },
      { price: '74000', filled: false },
    ],
    opened_at: new Date(Date.now() - 90 * 60_000).toISOString(),
    closed_at: null,
    expires_at: null,
    updated_at: new Date().toISOString(),
    ...overrides,
  }
}

function price(overrides: Partial<Price> = {}): Price {
  return {
    symbol: 'BTC/USDT:USDT',
    mark: '71000',
    source: 'last',
    unrealizedPnl: '41.2',
    at: Date.now(),
    ...overrides,
  }
}

describe('the size', () => {
  it('is what is still open once part of it has been closed', () => {
    // It was the filled size. After closing three quarters of a BTC long the
    // sheet said "size 0.5232" and put the loss at the stop on all of it --
    // the client's demo account, 2026-09-14.
    const trade = adaptTrade(
      summary({ status: 'scaling_out', filled_qty: '0.5232', closed_qty: '0.327' }),
      price({ mark: '78013.5' }),
    )
    expect(trade.qty).toBeCloseTo(0.1962, 10)
  })

  it('is what was traded once the position is closed', () => {
    const trade = adaptTrade(
      summary({ status: 'closed', filled_qty: '0.5232', closed_qty: '0.5232' }),
    )
    expect(trade.qty).toBeCloseTo(0.5232, 10)
  })
})

describe('the price', () => {
  it('comes from the live store', () => {
    const trade = adaptTrade(summary(), price())
    expect(trade.mark).toBe(71000)
    expect(trade.priceSource).toBe('last')
  })

  it('falls back to the entry when nothing recent arrived', () => {
    // Which draws the track as "no movement known" -- true -- rather than
    // inventing a price, which would not be.
    const trade = adaptTrade(summary())
    expect(trade.mark).toBe(trade.entry)
  })
})

describe('profit', () => {
  it('is the exchange figure while the position is open', () => {
    // Never computed here from a price and an entry: that produces a second
    // answer which disagrees with the exchange on fees, funding and the mark
    // method, and the exchange's is the one that settled.
    expect(adaptTrade(summary(), price({ unrealizedPnl: '41.2' })).pnl).toBe(41.2)
  })

  it('is the realized figure once it is closed', () => {
    const trade = adaptTrade(
      summary({ status: 'closed', realized_pnl: '212.4', exit_reason: 'take_profit' }),
      // A price still in the store for a symbol that has closed must not be
      // used: the position has a final number now.
      price({ unrealizedPnl: '999' }),
    )
    expect(trade.pnl).toBe(212.4)
    expect(trade.exit).toBe('tp')
  })

  it('gives two positions in one symbol their own live figure', () => {
    // Aron Demo held two EURAUD positions; keyed by symbol, both cards showed
    // whichever one the poll processed last.
    const first = summary({ trade_id: 103, symbol: 'EURAUD', side: 'short' })
    const second = summary({ trade_id: 115, symbol: 'EURAUD', side: 'short' })
    const prices = {
      '103': price({ symbol: 'EURAUD', mark: '1.65552', unrealizedPnl: '7.39' }),
      '115': price({ symbol: 'EURAUD', mark: '1.65552', unrealizedPnl: '-5.41' }),
    }

    const adapted = adaptTrades([first, second], prices)
    expect(adapted[0].pnl).toBe(7.39)
    expect(adapted[1].pnl).toBe(-5.41)
  })
})

describe('why it ended', () => {
  // The map's keys were `take_profit`/`stop_loss`/`trailing_stop`, which the
  // server has never sent: closed trades showed no badge, and a cancelled entry
  // showed "closed by hand". The client's demo account, 2026-09-14.
  it.each([
    ['tp', 'tp'],
    ['sl', 'sl'],
    ['trailing_sl', 'trailing'],
    ['manual', 'manual'],
    ['liquidation', 'liquidation'],
    ['reconciled', 'reconciled'],
  ])('reads the server value %s as %s', (reason, badge) => {
    expect(adaptTrade(summary({ status: 'closed', exit_reason: reason })).exit).toBe(badge)
  })

  it.each([
    ['cancelled', 'manual', 'cancelled'],
    ['expired', 'expired', 'expired'],
  ])('an entry %s before it filled says so, and draws no R', (status, reason, badge) => {
    const trade = adaptTrade(
      summary({ status, exit_reason: reason, filled_qty: '0', avg_entry: null, realized_pnl: '0' }),
    )
    expect(trade.exit).toBe(badge)
    expect(trade.rMultiple).toBeUndefined()
  })

  it('is zero rather than NaN when nothing has filled', () => {
    const trade = adaptTrade(summary({ filled_qty: '0', avg_entry: null }))
    expect(trade.pnlPercent).toBe(0)
    expect(Number.isNaN(trade.pnlPercent)).toBe(false)
  })
})

describe('R', () => {
  it('divides the result by what was risked', () => {
    // Forty dollars on a trade that risked twenty is 2R. Dollars alone say a
    // forty-dollar win is a forty-dollar win whatever it cost to make.
    const trade = adaptTrade(
      summary({ status: 'closed', realized_pnl: '40', planned_risk_usd: '20' }),
    )
    expect(trade.rMultiple).toBe(2)
  })

  it('is absent on an open position', () => {
    // R is what a finished trade returned. An open one has not returned it yet.
    expect(adaptTrade(summary()).rMultiple).toBeUndefined()
  })

  it('is absent rather than zero when nothing recorded a risk', () => {
    // Zero reads as "broke even"; this is "we do not know".
    const trade = adaptTrade(
      summary({ status: 'closed', realized_pnl: '40', planned_risk_usd: null }),
    )
    expect(trade.rMultiple).toBeUndefined()
  })
})

describe('buckets', () => {
  it.each([
    ['open', 'open'],
    ['scaling_out', 'open'],
    ['protection_failed', 'open'],
    ['pending', 'pending'],
    ['opening', 'pending'],
    ['closed', 'closed'],
    ['expired', 'closed'],
    ['denied', 'closed'],
  ])('puts %s in the %s tab', (status, bucket) => {
    expect(adaptTrade(summary({ status })).bucket).toBe(bucket)
  })

  it('sends an unrecognised status to closed rather than dropping it', () => {
    // A row that vanishes from every tab is a row nobody can act on. Closed is
    // the safe place to put one: visible, and not counted as live exposure.
    expect(adaptTrade(summary({ status: 'something_new' })).bucket).toBe('closed')
  })
})

describe('the ladder', () => {
  it('carries the rungs the track draws', () => {
    const legs = adaptTrade(summary()).legs.filter((l) => l.kind === 'tp')
    expect(legs.map((l) => l.price)).toEqual([72000, 73000, 74000])
    expect(legs.map((l) => l.status)).toEqual(['filled', 'pending', 'pending'])
  })

  it('adds the stop as a leg, marked by whether the venue holds it', () => {
    expect(adaptTrade(summary({ sl_confirmed: false })).legs.at(-1)).toMatchObject({
      kind: 'sl',
      price: 68000,
      status: 'pending',
    })
  })

  it('omits the stop leg when there is no stop', () => {
    const trade = adaptTrade(summary({ sl_price: null }))
    expect(trade.legs.every((l) => l.kind === 'tp')).toBe(true)
  })
})

describe('the stop', () => {
  it('is trailed only when it has actually moved', () => {
    expect(adaptTrade(summary()).trailed).toBe(false)
    expect(adaptTrade(summary({ sl_price: '70000' })).trailed).toBe(true)
  })

  it('reports whether the venue is holding it', () => {
    // The single most important bit on the card.
    expect(adaptTrade(summary({ sl_confirmed: false })).protected).toBe(false)
  })
})

describe('age', () => {
  it('counts from when it opened', () => {
    expect(adaptTrade(summary()).age).toBeGreaterThanOrEqual(89)
  })

  it('never goes negative on a clock skew', () => {
    expect(minutesSince(new Date(Date.now() + 60_000).toISOString())).toBe(0)
  })

  it('is zero for a missing timestamp rather than a nonsense number', () => {
    expect(minutesSince(null)).toBe(0)
  })
})

describe('adapting a list', () => {
  it('matches each trade to its own symbol price', () => {
    const trades = adaptTrades([summary(), summary({ trade_id: 2, symbol: 'ETH/USDT:USDT' })], {
      'BTC/USDT:USDT': price({ mark: '71000' }),
      'ETH/USDT:USDT': price({ symbol: 'ETH/USDT:USDT', mark: '3100' }),
    })
    expect(trades.map((t) => t.mark)).toEqual([71000, 3100])
  })

  it('handles a symbol with no price at all', () => {
    const [trade] = adaptTrades([summary()], {})
    expect(trade.mark).toBe(70000)
  })
})

// ------------------------------------------------------------------ timeline

function detail(overrides: Partial<TradeDetail> = {}): TradeDetail {
  return {
    ...summary(),
    bracket_mode: 'native',
    planned_notional_usd: '7000',
    funding_paid: '-0.4',
    deny_reason: null,
    deny_details: null,
    risk_profile_snapshot: null,
    correlation_id: 'c'.repeat(32),
    signal_id: 7,
    legs: [],
    orders: [],
    fills: [],
    ...overrides,
  }
}

function order(overrides: Partial<Order> = {}): Order {
  return {
    order_id: 1,
    client_order_id: null,
    exchange_order_id: null,
    purpose: 'entry',
    type: 'market',
    status: 'filled',
    price: null,
    amount: '0.1',
    filled: '0.1',
    average: '70000',
    reduce_only: false,
    created_at: '2026-09-01T10:00:00Z',
    ...overrides,
  }
}

describe('the trade timeline', () => {
  it('is empty before the detail has loaded, rather than guessed at', () => {
    // The card's own fields could be used to invent "opened" and "closed"
    // lines, and they would be the only two rows on a trade with a dozen. A
    // partial history that looks complete is worse than a visible wait.
    expect(buildTimeline(undefined)).toEqual([])
  })

  it('puts every row in the order it happened', () => {
    const events = buildTimeline(
      detail({
        opened_at: '2026-09-01T10:00:05Z',
        closed_at: '2026-09-01T12:00:00Z',
        realized_pnl: '85',
        exit_reason: 'tp',
        orders: [
          order({ created_at: '2026-09-01T10:00:00Z' }),
          order({ order_id: 2, purpose: 'sl', created_at: '2026-09-01T10:00:06Z' }),
        ],
        fills: [
          {
            fill_id: 1,
            price: '70000',
            qty: '0.1',
            fee: '0.7',
            fee_asset: 'USDT',
            filled_at: '2026-09-01T10:00:03Z',
          },
        ],
        legs: [
          {
            leg_index: 1,
            kind: 'tp',
            status: 'filled',
            target_price: '72000',
            share_pct: '50',
            planned_qty: '0.05',
            filled_qty: '0.05',
            realized_pnl: '85',
            hit_at: '2026-09-01T11:30:00Z',
          },
        ],
      }),
    )

    expect(events.map((event) => event.label)).toEqual([
      'orderPlaced',
      'filled',
      'opened',
      'orderPlaced',
      'targetHit',
      'closed',
    ])
  })

  it('leaves a leg that never filled out of the history', () => {
    // A pending target is a plan, not an event. Drawing it on the timeline
    // would say a target was hit when the position is still waiting for it.
    const events = buildTimeline(
      detail({
        opened_at: null,
        legs: [
          {
            leg_index: 2,
            kind: 'tp',
            status: 'pending',
            target_price: '73000',
            share_pct: '50',
            planned_qty: '0.05',
            filled_qty: '0',
            realized_pnl: null,
            hit_at: null,
          },
        ],
      }),
    )

    expect(events).toEqual([])
  })

  it('colours a stop by what it actually settled, not by being a stop', () => {
    // A stop moved to break-even is hit for zero. Painting every stop red would
    // report a loss the account never took.
    const [event] = buildTimeline(
      detail({
        opened_at: null,
        legs: [
          {
            leg_index: 1,
            kind: 'sl',
            status: 'filled',
            target_price: '70000',
            share_pct: '100',
            planned_qty: '0.1',
            filled_qty: '0.1',
            realized_pnl: '0',
            hit_at: '2026-09-01T11:00:00Z',
          },
        ],
      }),
    )

    expect(event.label).toBe('stopHit')
    expect(event.tone, 'break-even is neither a win nor a loss').toBe('neutral')
  })

  it('carries the purpose of an order, not just its mechanism', () => {
    // An entry and an emergency close are both `market`. A timeline that showed
    // the type would print the same line for opening and for bailing out.
    const [event] = buildTimeline(
      detail({ opened_at: null, orders: [order({ purpose: 'close', type: 'market' })] }),
    )

    expect(event.labelVars?.purpose).toBe('close')
  })
})
