/**
 * The dashboard's three sources, merged.
 *
 * The decisions worth pinning down are about honesty rather than arithmetic:
 * only a healthy account reads as healthy, equity is what the venues say rather
 * than what our own trade history implies, and a refused signal belongs in the
 * ticker as much as a traded one.
 */

import { describe, expect, it } from 'vitest'

import { FRESH_MS, type Price } from '@/app/prices'
import {
  adaptAccounts,
  adaptBalanceCurve,
  adaptCurve,
  adaptDailyCurve,
  adaptFeed,
  adaptImportantMarkets,
  adaptPositions,
  adaptToday,
  botStatus,
} from '@/features/dashboard/adapt'
import type { Account, Report, SignalSummary, SystemState } from '@/shared/api/types'

function report(overrides: Partial<Report> = {}): Report {
  return {
    since: '2026-09-15T00:00:00Z',
    until: '2026-09-21T12:00:00Z',
    trades: 2,
    wins: 1,
    losses: 1,
    win_rate: '50',
    realized_pnl: '10',
    fees: '2',
    net: '8',
    avg_r: '0.5',
    best: '12',
    worst: '-4',
    max_drawdown: '4',
    equity: [],
    closed: [],
    by_channel: [],
    by_symbol: [],
    by_account: [],
    signals: { signals: 4, wins: 1, losses: 1, rejected: 2, open: 1 },
    daily: [],
    balance: [],
    ...overrides,
  }
}

function state(overrides: Partial<SystemState> = {}): SystemState {
  return {
    generated_at: new Date().toISOString(),
    trading_allowed: true,
    kill_switch: false,
    kill_reason: null,
    kill_by: null,
    paused_until: null,
    accounts: [
      {
        account_id: 1,
        label: 'bingx-testnet',
        environment: 'testnet',
        health: 'healthy',
        open_positions: 1,
        trades_today: 7,
        tp_today: 3,
        sl_today: 1,
        realized_pnl_today: '128.4',
        fees_today: '4.2',
      },
    ],
    positions: [
      {
        trade_id: 1,
        symbol: 'BTC/USDT:USDT',
        side: 'long',
        status: 'open',
        qty: '0.1',
        avg_entry: '70000',
        stop: '68000',
        trailed: false,
        protected: true,
        targets_done: 1,
        targets_total: 3,
        mark: '70500',
        unrealized_pnl: '35',
      },
    ],
    channels_trading: 1,
    channels_monitoring: 2,
    channels_total: 3,
    pending_notifications: 0,
    timezone: 'Asia/Tehran',
    live_trading_enabled: false,
    ...overrides,
  }
}

const account: Account = {
  account_id: 1,
  label: 'bingx-testnet',
  exchange: 'bingx',
  environment: 'testnet',
  is_enabled: true,
  priority: 1,
  position_mode: 'hedge',
  margin_mode: 'isolated',
  default_leverage: 5,
  health: 'healthy',
  health_error: null,
  last_health_at: null,
  consecutive_failures: 0,
  key_fingerprint: 'abc',
  key_version: 1,
  has_credentials: true,
  balance_free: '10480.5',
  balance_total: '10480.5',
  balance_asset: 'VST',
  balance_at: new Date().toISOString(),
  created_at: new Date().toISOString(),
}

describe('accounts', () => {
  it('takes the balance from the venue snapshot', () => {
    // Not derived from our own trade history: a disagreement between the two is
    // exactly what the balance snapshots exist to make visible.
    expect(adaptAccounts(state(), [account])[0].balance).toBe(10480.5)
  })

  it('draws the stored balance samples as the trend', () => {
    // A constant empty list before: every card said "no history".
    const withTrend = { ...account, balance_trend: ['99262', '99246.16', '99225.79'] }
    expect(adaptAccounts(state(), [withTrend])[0].trend).toEqual([99262, 99246.16, 99225.79])
  })

  it('shows no balance rather than a wrong one when none was sampled', () => {
    expect(adaptAccounts(state(), [])[0].balance).toBe(0)
  })

  it.each([
    ['healthy', 'long'],
    ['degraded', 'neutral'],
    ['unknown', 'neutral'],
    ['unhealthy', 'neutral'],
  ])('reads %s as %s', (health, tone) => {
    // Only healthy is good news. Degraded and unknown are both states where a
    // signal may not trade, and green would be a comfortable lie.
    const rows = adaptAccounts(state({ accounts: [{ ...state().accounts[0], health }] }), [])
    expect(rows[0].health).toBe(tone)
  })

  it('maps testnet to the demo badge the card renders', () => {
    expect(adaptAccounts(state(), [])[0].env).toBe('demo')
  })
})

describe('positions', () => {
  it('prefers a live price over the one the request carried', () => {
    const prices: Record<string, Price> = {
      'BTC/USDT:USDT': {
        symbol: 'BTC/USDT:USDT',
        mark: '71000',
        source: 'last',
        unrealizedPnl: '41.2',
        at: Date.now(),
      },
    }
    const [position] = adaptPositions(state(), prices, new Map())
    expect(position.mark).toBe(71000)
    expect(position.priceSource).toBe('last')
    expect(position.pnl).toBe(41.2)
  })

  it('falls back to the mark the server cached, so a cold open is not blank', () => {
    const [position] = adaptPositions(state(), {}, new Map())
    expect(position.mark).toBe(70500)
    expect(position.priceSource).toBeUndefined()
    expect(position.pnl).toBe(35)
  })

  it('falls back to the entry when neither has a price', () => {
    const blank = state({
      positions: [{ ...state().positions[0], mark: null, unrealized_pnl: null }],
    })
    const [position] = adaptPositions(blank, {}, new Map())
    expect(position.mark).toBe(70000)
  })

  it('reproduces the ladder shape from the counts', () => {
    const [position] = adaptPositions(state(), {}, new Map())
    expect(position.targets.map((t) => t.filled)).toEqual([true, false, false])
  })

  it('names the account by its own id, not by the trade id', () => {
    // Trade 5 on account 1 looked up label 5 and named nobody.
    const labelled = state({ positions: [{ ...state().positions[0], trade_id: 5, account_id: 1 }] })
    const [position] = adaptPositions(labelled, {}, new Map([[1, 'دمو بینگ ایکس']]))
    expect(position.account).toBe('دمو بینگ ایکس')
  })

  it('reads the percentage on the margin, as the positions tab does', () => {
    // 0.1 BTC at 70,000 is 7,000 of notional; at 5x that is 1,400 of margin, and
    // 35 of open profit is 2.5% of it -- not the 0.5% the price moved.
    const leveraged = state({ positions: [{ ...state().positions[0], leverage: 5 }] })
    const [position] = adaptPositions(leveraged, {}, new Map())
    expect(position.pnlPercent).toBeCloseTo(2.5)
  })
})

describe('important market prices', () => {
  const now = Date.parse('2026-09-22T12:00:00Z')

  it('is derived only from open positions and pending orders, one tile per coin', () => {
    const btc = state().positions[0]
    const snapshot = state({
      generated_at: new Date(now).toISOString(),
      positions: [
        btc,
        { ...btc, trade_id: 2, status: 'pending', avg_entry: null },
        {
          ...btc,
          trade_id: 3,
          symbol: 'SOL/USDT:USDT',
          status: 'opening',
          mark: '145.25',
          avg_entry: null,
        },
      ],
    })

    const markets = adaptImportantMarkets(snapshot, {}, now)

    expect(markets.map((market) => market.ticker)).toEqual(['BTC', 'SOL'])
    expect(markets[0]).toMatchObject({ open: 1, pending: 1, price: 70500, quote: 'USDT' })
    expect(markets[1]).toMatchObject({ open: 0, pending: 1, price: 145.25 })
  })

  it('updates from the websocket price instead of the cold-open snapshot', () => {
    const prices: Record<string, Price> = {
      'BTC/USDT:USDT': {
        symbol: 'BTC/USDT:USDT',
        mark: '71234.5',
        source: 'last',
        unrealizedPnl: '44',
        at: now,
      },
    }

    const [market] = adaptImportantMarkets(
      state({ generated_at: new Date(now).toISOString() }),
      prices,
      now,
    )

    expect(market.price).toBe(71234.5)
    expect(market.priceSource).toBe('last')
  })

  it('shows no number after the live price expires instead of reviving the older snapshot', () => {
    const prices: Record<string, Price> = {
      'BTC/USDT:USDT': {
        symbol: 'BTC/USDT:USDT',
        mark: '71234.5',
        source: 'last',
        unrealizedPnl: '44',
        at: now - FRESH_MS - 1,
      },
    }

    const [market] = adaptImportantMarkets(
      state({ generated_at: new Date(now).toISOString() }),
      prices,
      now,
    )

    expect(market.price).toBeNull()
    expect(market.priceSource).toBeUndefined()
  })

  it('disappears completely when nothing is open or waiting', () => {
    expect(adaptImportantMarkets(state({ positions: [] }), {}, now)).toEqual([])
  })
})

describe('the day counters', () => {
  it('uses the server tally and keeps the client invariant explicit', () => {
    const summary = adaptToday(report())
    expect(summary).toEqual({ wins: 1, losses: 1, signals: 4, denied: 2, open: 1 })
    expect(summary.signals).toBe(summary.wins + summary.losses + summary.denied)
  })

  it('is all zeros before anything has loaded', () => {
    expect(adaptToday(undefined)).toEqual({
      wins: 0,
      losses: 0,
      signals: 0,
      denied: 0,
      open: 0,
    })
  })
})

describe('the dashboard chart views', () => {
  it('draws venue balances independently of cumulative P&L', () => {
    const points = adaptBalanceCurve(
      report({
        balance: [
          { at: '2026-09-20T00:00:00Z', total: '1000' },
          { at: '2026-09-21T00:00:00Z', total: '1012.5' },
        ],
      }),
    )
    expect(points.map((point) => point.value)).toEqual([1000, 1012.5])
  })

  it('draws one net result per owner-local day', () => {
    const points = adaptDailyCurve(
      report({
        daily: [
          { day: '2026-09-20', net: '-4', trades: 1, wins: 0 },
          { day: '2026-09-21', net: '12', trades: 1, wins: 1 },
        ],
      }),
    )
    expect(points.map((point) => point.value)).toEqual([-4, 12])
    expect(points[0].time).toBeLessThan(points[1].time)
  })
})

describe('the bot status', () => {
  const now = Date.parse('2026-09-14T04:46:49Z')

  it('says paused, and until when, while a pause is running', () => {
    // It read the kill switch only: paused from the bot, the card said "running".
    const paused = state({
      trading_allowed: false,
      paused_until: '2026-09-14T05:46:49Z',
    })
    expect(botStatus(paused, now)).toEqual({ kind: 'paused', until: '2026-09-14T05:46:49Z' })
  })

  it('is running again once the pause has run out', () => {
    const lapsed = state({ trading_allowed: true, paused_until: '2026-09-14T04:00:00Z' })
    expect(botStatus(lapsed, now)).toEqual({ kind: 'running' })
  })

  it('names the kill switch before a pause', () => {
    const both = state({
      kill_switch: true,
      trading_allowed: false,
      paused_until: '2026-09-14T05:46:49Z',
    })
    expect(botStatus(both, now)).toEqual({ kind: 'stopped', killed: true })
  })

  it('is stopped when trading is not allowed for any other reason', () => {
    expect(botStatus(state({ trading_allowed: false }), now)).toEqual({
      kind: 'stopped',
      killed: false,
    })
  })
})

describe('the feed clock', () => {
  it('measures "ago" against the clock it is given', () => {
    const posted = Date.parse('2026-09-14T03:27:11Z')
    const signal = {
      signal_id: 5,
      symbol: 'BTC/USDT:USDT',
      symbol_raw: 'BTC',
      channel_title: 'Crypto Test',
      posted_at: new Date(posted).toISOString(),
      received_at: new Date(posted).toISOString(),
      reject_reason: null,
      outcomes: [{ deny_code: null }],
    }
    const [early] = adaptFeed([signal] as never, 5, posted + 60_000)
    const [later] = adaptFeed([signal] as never, 5, posted + 16 * 60_000)
    expect(early.ago).toBe(1)
    expect(later.ago).toBe(16)
  })
})

describe('the ticker', () => {
  function signal(overrides: Partial<SignalSummary> = {}): SignalSummary {
    return {
      signal_id: 1,
      raw_message_id: 1,
      channel_id: 1,
      channel_title: 'Crypto Signals',
      signal_type: 'open',
      symbol: 'BTC/USDT:USDT',
      symbol_raw: 'BTC',
      side: 'long',
      stop_loss: null,
      leverage_hint: null,
      targets: [],
      confidence: '0.9',
      parser: 'llm',
      language: 'fa',
      reject_reason: null,
      route_denial_code: null,
      route_denial_detail: null,
      raw_text: null,
      posted_at: new Date(Date.now() - 120_000).toISOString(),
      received_at: new Date().toISOString(),
      outcomes: [
        {
          account_id: 1,
          account_label: 'a',
          trade_id: 1,
          status: 'open',
          deny_code: null,
          deny_details: null,
          filled_qty: null,
          avg_entry: null,
        },
      ],
      ...overrides,
    }
  }

  it('shows a refused signal, not only a traded one', () => {
    // A feed that only showed trades would look dead on a day when everything
    // was correctly refused -- which is the day somebody most wants to look.
    const feed = adaptFeed([
      signal(),
      signal({
        signal_id: 2,
        outcomes: [
          {
            account_id: 1,
            account_label: 'a',
            trade_id: null,
            status: 'denied',
            deny_code: 'max_total_notional',
            deny_details: null,
            filled_qty: null,
            avg_entry: null,
          },
        ],
      }),
    ])
    expect(feed.map((f) => f.outcome)).toEqual(['traded', 'denied'])
    expect(feed[1].why).toBe('max_total_notional')
  })

  it('keeps the deny reason as a code', () => {
    const [item] = adaptFeed([
      signal({
        outcomes: [
          {
            account_id: 1,
            account_label: 'a',
            trade_id: null,
            status: 'denied',
            deny_code: 'kill_switch',
            deny_details: null,
            filled_qty: null,
            avg_entry: null,
          },
        ],
      }),
    ])
    expect(item.why).toBe('kill_switch')
    expect(item.channel).toBeUndefined()
  })

  it('shows one line per signal however many accounts it touched', () => {
    // The dashboard is a glance. The per-account breakdown is one tap away.
    const feed = adaptFeed([
      signal({
        outcomes: [
          {
            account_id: 1,
            account_label: 'a',
            trade_id: 1,
            status: 'open',
            deny_code: null,
            deny_details: null,
            filled_qty: null,
            avg_entry: null,
          },
          {
            account_id: 2,
            account_label: 'b',
            trade_id: null,
            status: 'denied',
            deny_code: 'kill_switch',
            deny_details: null,
            filled_qty: null,
            avg_entry: null,
          },
        ],
      }),
    ])
    expect(feed).toHaveLength(1)
    expect(feed[0].outcome).toBe('traded')
  })

  it('is capped', () => {
    expect(
      adaptFeed(
        Array.from({ length: 20 }, () => signal()),
        5,
      ),
    ).toHaveLength(5)
  })
})

describe('the curve', () => {
  it('is empty before the report arrives', () => {
    expect(adaptCurve(undefined)).toEqual([])
  })
})
