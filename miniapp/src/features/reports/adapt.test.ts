/**
 * The report, into what the screen draws.
 *
 * Two decisions get enforced here. A trade with no recorded risk is left out of
 * the *distribution* but stays in the totals -- because it really happened, and
 * a missing R is not a zero one. And the equity curve keeps real timestamps,
 * because an even axis makes a quiet fortnight look like a busy afternoon.
 */

import { describe, expect, it } from 'vitest'

import { adaptClosed, adaptCosts, adaptCurve, adaptExits } from '@/features/reports/adapt'
import type { Report } from '@/shared/api/types'

function report(overrides: Partial<Report> = {}): Report {
  return {
    since: new Date(Date.now() - 86_400_000).toISOString(),
    until: new Date().toISOString(),
    trades: 2,
    wins: 1,
    losses: 1,
    win_rate: '50',
    realized_pnl: '20',
    fees: '3',
    net: '17',
    avg_r: '0.5',
    best: '40',
    worst: '-20',
    max_drawdown: '20',
    equity: [
      { at: new Date(Date.now() - 7_200_000).toISOString(), equity: '40', trade_id: 1 },
      { at: new Date(Date.now() - 3_600_000).toISOString(), equity: '20', trade_id: 2 },
    ],
    closed: [
      {
        trade_id: 1,
        channel: 'A',
        symbol: 'BTC/USDT:USDT',
        r: '2',
        net: '40',
        exit: 'tp',
      },
      {
        trade_id: 2,
        channel: 'B',
        symbol: 'ETH/USDT:USDT',
        r: '-1',
        net: '-20',
        exit: 'sl',
      },
    ],
    by_channel: [],
    by_symbol: [],
    by_account: [],
    signals: { signals: 2, wins: 1, losses: 1, rejected: 0, open: 0 },
    daily: [],
    balance: [],
    ...overrides,
  }
}

describe('the closed rows', () => {
  it('carry R and the exit the distribution colours by', () => {
    const rows = adaptClosed(report())
    expect(rows.map((r) => r.r)).toEqual([2, -1])
    expect(rows.map((r) => r.exit)).toEqual(['tp', 'sl'])
  })

  it('leaves out a trade with no recorded risk', () => {
    // A missing R is not a zero one, and a zero would sit in the middle of the
    // histogram as if the trade had broken even.
    const rows = adaptClosed(
      report({
        closed: [
          { trade_id: 1, channel: 'A', symbol: 'BTC', r: null, net: '40', exit: 'manual' },
          { trade_id: 2, channel: 'A', symbol: 'BTC', r: '1', net: '21', exit: 'tp' },
        ],
      }),
    )
    expect(rows).toHaveLength(1)
    expect(rows[0].r).toBe(1)
  })

  it('keeps that trade in the totals, which come from the server', () => {
    // The row is excluded from the shape and not from the sums: the server
    // counted it, and a screen that quietly disagreed with its own header would
    // be worse than one bar short.
    const source = report({
      trades: 2,
      realized_pnl: '61',
      closed: [
        { trade_id: 1, channel: 'A', symbol: 'BTC', r: null, net: '40', exit: 'manual' },
        { trade_id: 2, channel: 'A', symbol: 'BTC', r: '1', net: '21', exit: 'tp' },
      ],
    })
    expect(adaptClosed(source)).toHaveLength(1)
    expect(source.trades).toBe(2)
  })

  it("reads the server's own exit names", () => {
    // The map was keyed on take_profit / stop_loss, which the server never
    // sends, so the client's stop and target exits both read "closed by hand".
    const exits = ['tp', 'sl', 'trailing_sl', 'liquidation', 'reconciled', 'signal_close']
    const rows = adaptClosed(
      report({
        closed: exits.map((exit, i) => ({
          trade_id: i + 1,
          channel: 'A',
          symbol: 'B',
          r: '1',
          net: '1',
          exit,
        })),
      }),
    )
    expect(rows.map((row) => row.exit)).toEqual([
      'tp',
      'sl',
      'trailing',
      'liquidation',
      'reconciled',
      'manual',
    ])
  })

  it('falls back to manual for an exit reason it does not know', () => {
    const rows = adaptClosed(
      report({
        closed: [{ trade_id: 1, channel: 'A', symbol: 'B', r: '1', net: '1', exit: 'added_later' }],
      }),
    )
    expect(rows[0].exit).toBe('manual')
  })

  it('is empty rather than throwing with no report yet', () => {
    expect(adaptClosed(undefined)).toEqual([])
  })
})

describe('how they ended', () => {
  it('counts every closed trade, with an R or without, in the bar order', () => {
    const exits = adaptExits(
      report({
        closed: [
          { trade_id: 1, channel: 'A', symbol: 'B', r: '-1', net: '-9', exit: 'sl' },
          { trade_id: 2, channel: 'A', symbol: 'B', r: null, net: '4', exit: 'tp' },
          { trade_id: 3, channel: 'A', symbol: 'B', r: '2', net: '18', exit: 'tp' },
        ],
      }),
    )
    expect(exits).toEqual([
      { exit: 'tp', n: 2 },
      { exit: 'sl', n: 1 },
    ])
  })

  it('is empty with no report', () => {
    expect(adaptExits(undefined)).toEqual([])
  })
})

describe('the equity curve', () => {
  it('keeps real timestamps', () => {
    // An even axis makes a quiet fortnight look identical to a busy afternoon,
    // and the shape of the gap is part of what a person is reading.
    const points = adaptCurve(report())
    expect(points).toHaveLength(2)
    expect(points[1].time - points[0].time).toBeGreaterThan(3_000)
  })

  it('is sorted', () => {
    const points = adaptCurve(report())
    expect(points[0].time).toBeLessThan(points[1].time)
  })

  it('nudges a duplicate second rather than dropping the point', () => {
    // Two trades closing in the same second is ordinary. The chart refuses
    // duplicate timestamps; losing a point would understate the curve.
    const at = new Date().toISOString()
    const points = adaptCurve(
      report({
        equity: [
          { at, equity: '10', trade_id: 1 },
          { at, equity: '20', trade_id: 2 },
        ],
      }),
    )
    expect(points).toHaveLength(2)
    expect(points[1].time).toBe(points[0].time + 1)
  })

  it('is empty with no report', () => {
    expect(adaptCurve(undefined)).toEqual([])
  })
})

describe('costs', () => {
  it('reports the fees the server totalled', () => {
    expect(adaptCosts(report()).fees).toBe(3)
  })

  it('reports zero funding, which means "not summarised"', () => {
    // Funding is per position and the report does not aggregate it. Shown only
    // beside fees, where the honest reading is that fees are the part we total.
    expect(adaptCosts(report()).funding).toBe(0)
  })
})
