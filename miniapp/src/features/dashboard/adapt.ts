/**
 * The dashboard's data, from `/system/state`, `/reports` and the live prices.
 *
 * **Three sources rather than one, because they answer three questions.**
 * `/system/state` is what is true right now -- what is open, which accounts are
 * healthy, whether trading is allowed. `/reports` is what the period did.
 * The price store is what is moving. Merging them on the server would mean a
 * dashboard request that fanned out to the venue, which is the one thing this
 * screen must never do: it is opened *because* something is worrying somebody.
 *
 * **Today's counters come from the accounts, not from a second query.**
 * `/system/state` already carries each account's trades, take-profits and stops
 * for the owner's day, because the bot's `/status` needed exactly that. Summing
 * them here is cheaper than asking again and cannot disagree with the per
 * account rows shown underneath.
 */

import { FRESH_MS, type Price } from '@/app/prices'
import type { Account, Report, SignalSummary, SystemState } from '@/shared/api/types'

function num(value: string | null | undefined, fallback = 0): number {
  if (value === null || value === undefined || value === '') return fallback
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : fallback
}

export interface AdaptedAccount {
  id: number
  label: string
  venue: 'BingX' | 'mt5' | 'paper'
  env: 'live' | 'demo' | 'paper'
  /** The card's tone: healthy reads long, anything else reads neutral. */
  health: 'long' | 'short' | 'neutral'
  balance: number
  asset: string
  open: number
  notional: number
  /** A sparkline. Empty until there is history to draw one from. */
  trend: number[]
}

const ENVIRONMENTS: Record<string, AdaptedAccount['env']> = {
  live: 'live',
  testnet: 'demo',
  paper: 'paper',
}

export function adaptAccounts(
  state: SystemState | undefined,
  accounts: Account[] | undefined,
): AdaptedAccount[] {
  if (!state) return []
  const balances = new Map(accounts?.map((a) => [a.account_id, a]) ?? [])
  return state.accounts.map((line) => {
    const detail = balances.get(line.account_id)
    const venue: AdaptedAccount['venue'] =
      detail?.exchange === 'mt5' ? 'mt5' : detail?.exchange === 'paper' ? 'paper' : 'BingX'
    const demo = ENVIRONMENTS[line.environment] === 'demo'
    return {
      id: line.account_id,
      label: line.label,
      venue,
      env: ENVIRONMENTS[line.environment] ?? 'paper',
      // Only "healthy" is good news. Degraded, unknown and disabled are all
      // states where a signal may not trade, and colouring them green would be
      // the screen telling a comfortable lie.
      health: line.health === 'healthy' ? 'long' : 'neutral',
      balance: num(detail?.balance_total),
      // VST is BingX's demo asset. A hosted MT5 demo settles in its own
      // currency (USD for Aron), and a missing snapshot must not relabel it.
      asset: detail?.balance_asset ?? (venue === 'mt5' ? 'USD' : demo ? 'VST' : 'USDT'),
      open: line.open_positions,
      // Notional needs a mark per position; the account rows do not carry one
      // and the dashboard shows the total elsewhere. Zero here means "not
      // attributed to this account", and the exposure meter is fed separately.
      notional: 0,
      // The stored balance samples. This was a constant empty list, so every
      // card said "no history" while the server was taking a sample a minute.
      trend: (detail?.balance_trend ?? []).map((value) => num(value)),
    }
  })
}

export interface AdaptedPosition {
  id: number
  symbol: string
  side: 'long' | 'short'
  entry: number
  stop: number
  mark: number
  priceSource?: 'last' | 'mark'
  pnl: number
  pnlPercent: number
  account: string
  protected: boolean
  targets: { price: number; filled: boolean }[]
}

export interface ImportantMarket {
  /** The venue's canonical symbol; this is also the live-price store key. */
  symbol: string
  /** Compact ticker and quote for a small dashboard tile. */
  ticker: string
  quote: string
  price: number | null
  priceSource?: 'last' | 'mark'
  open: number
  pending: number
}

const WAITING_STATUSES = new Set(['pending', 'opening'])

/**
 * Prices worth putting on the dashboard right now.
 *
 * The watchlist is deliberately not a preference list that can go stale. It is
 * derived from the active trades the server already returned: a coin enters
 * when it has a resting entry or a live position and disappears when the last
 * one closes or expires. Duplicate trades in different accounts collapse into
 * one coin tile, with both reasons counted.
 *
 * A WebSocket price wins over the cold-open REST value. Once a socket value is
 * stale it becomes blank rather than falling back to the now older REST value;
 * that fallback would make a dead feed look healthy. The REST value itself is
 * accepted only for the same freshness window after the snapshot was made.
 */
export function adaptImportantMarkets(
  state: SystemState | undefined,
  prices: Record<string, Price>,
  now: number = Date.now(),
): ImportantMarket[] {
  if (!state) return []

  const generatedAt = Date.parse(state.generated_at)
  const statePriceIsFresh = Number.isFinite(generatedAt) && Math.abs(now - generatedAt) <= FRESH_MS
  const grouped = new Map<
    string,
    ImportantMarket & { serverPrice: number | null; serverSource?: 'last' | 'mark' }
  >()

  for (const position of state.positions) {
    const [ticker = position.symbol, pair = ''] = position.symbol.split('/', 2)
    const quote = pair.split(':', 1)[0] ?? ''
    const existing = grouped.get(position.symbol) ?? {
      symbol: position.symbol,
      ticker,
      quote,
      price: null,
      open: 0,
      pending: 0,
      serverPrice: null,
    }

    if (WAITING_STATUSES.has(position.status)) existing.pending += 1
    else existing.open += 1

    if (existing.serverPrice === null && position.mark !== null) {
      existing.serverPrice = num(position.mark)
      existing.serverSource = position.price_source ?? undefined
    }
    grouped.set(position.symbol, existing)
  }

  return [...grouped.values()]
    .map(({ serverPrice, serverSource, ...market }) => {
      const live = prices[market.symbol]
      const liveIsFresh = live !== undefined && now - live.at <= FRESH_MS
      return {
        ...market,
        price: live
          ? liveIsFresh
            ? num(live.mark)
            : null
          : statePriceIsFresh
            ? serverPrice
            : null,
        priceSource: live
          ? liveIsFresh
            ? live.source
            : undefined
          : statePriceIsFresh
            ? serverSource
            : undefined,
      }
    })
    .sort((a, b) => b.open - a.open || b.pending - a.pending || a.ticker.localeCompare(b.ticker))
}

/**
 * The open positions, with whatever price the socket last pushed.
 *
 * `mark` and `unrealized_pnl` arrive on `/system/state` too -- read from the
 * server's own cache of the same stream -- so a cold open paints a number
 * before the first frame lands. The live store wins when it has something
 * fresher, which after a second or two it always does.
 */
export function adaptPositions(
  state: SystemState | undefined,
  prices: Record<string, Price>,
  accountLabels: Map<number, string>,
): AdaptedPosition[] {
  if (!state) return []
  return state.positions.map((position) => {
    const live = prices[String(position.trade_id)] ?? prices[position.symbol]
    const entry = num(position.avg_entry)
    const mark = live ? num(live.mark, entry) : num(position.mark, entry)
    const pnl = live ? num(live.unrealizedPnl) : num(position.unrealized_pnl)
    const qty = num(position.qty)
    const notional = entry * qty
    const leverage = position.leverage && position.leverage > 0 ? position.leverage : 1
    return {
      id: position.trade_id,
      symbol: position.symbol,
      side: position.side === 'short' ? 'short' : 'long',
      entry,
      stop: num(position.stop),
      mark,
      priceSource: live?.source ?? position.price_source ?? undefined,
      pnl,
      // On the margin, as the positions tab and the venue's own ROI read it. This
      // was the bare price move, so one position said -0.14% here and -0.45%
      // one tab over.
      pnlPercent: notional > 0 ? (pnl / notional) * 100 * leverage : 0,
      // By the account id. It was looked up by the *trade* id, which named the
      // wrong account or none.
      account:
        position.account_id !== undefined ? (accountLabels.get(position.account_id) ?? '') : '',
      protected: position.protected,
      // `/system/state` carries the counts rather than the rungs -- the
      // dashboard draws a compact track and the positions tab draws the real
      // one. Filled-then-pending reproduces the shape without a second request.
      targets: Array.from({ length: position.targets_total }, (_, i) => ({
        price: 0,
        filled: i < position.targets_done,
      })),
    }
  })
}

export type BotStatus =
  { kind: 'running' } | { kind: 'paused'; until: string } | { kind: 'stopped'; killed: boolean }

/**
 * What the bot is doing, as the dashboard's status card says it.
 *
 * **It read the kill switch and nothing else.** Paused from the bot with
 * `/pause`, every new signal was refused for an hour while the first screen of
 * the app said "running", green. Found on the client's demo account,
 * 2026-09-14. The server's `trading_allowed` already folds the kill switch, the
 * pause and the master switch into one answer; this names which one it was.
 */
export function botStatus(state: SystemState | undefined, now: number = Date.now()): BotStatus {
  if (!state) return { kind: 'running' }
  if (state.kill_switch) return { kind: 'stopped', killed: true }
  if (state.paused_until && Date.parse(state.paused_until) > now) {
    return { kind: 'paused', until: state.paused_until }
  }
  if (!state.trading_allowed) return { kind: 'stopped', killed: false }
  return { kind: 'running' }
}

export interface AdaptedToday {
  wins: number
  losses: number
  signals: number
  denied: number
  open: number
}

/**
 * The selected report window's four headline counters.
 *
 * **"Refused" was `trades - wins - losses`.** That is every trade that has not
 * *finished* -- an open position, an entry still resting -- so two healthy
 * signals waiting to fill showed as "2 refused" beside "2 signals" that were in
 * fact trades. A refusal is a signal no account took: every outcome denied, or
 * no route at all, or a message that never became a signal.
 */
export function adaptToday(report: Report | undefined): AdaptedToday {
  const tally = report?.signals
  if (!tally) return { wins: 0, losses: 0, signals: 0, denied: 0, open: 0 }
  return {
    wins: tally.wins,
    losses: tally.losses,
    signals: tally.wins + tally.losses + tally.rejected,
    denied: tally.rejected,
    open: tally.open,
  }
}

export interface AdaptedFeedItem {
  id: number
  symbol: string
  outcome: 'traded' | 'denied'
  /** Where it came from, on a signal that traded. */
  channel?: string
  /** The deny *code* on one that did not. The words come from `/meta/enums`. */
  why?: string
  ago: number
}

/**
 * The last few messages, with what happened to them.
 *
 * The ticker's whole job is to answer "is it still reading" without opening the
 * signals tab, so a refused signal belongs here as much as a traded one -- a
 * feed that only showed trades would look dead on a day when everything was
 * correctly refused.
 *
 * A signal routed to several accounts shows one line. The dashboard is a
 * glance; the per-account breakdown is one tap away and belongs there.
 */
export function adaptFeed(
  signals: SignalSummary[] | undefined,
  limit = 5,
  now: number = Date.now(),
): AdaptedFeedItem[] {
  if (!signals) return []
  return signals.slice(0, limit).map((signal) => {
    const traded = signal.outcomes.some((outcome) => outcome.deny_code === null)
    const refused = signal.outcomes.find((outcome) => outcome.deny_code !== null)
    return {
      id: signal.signal_id,
      symbol: signal.symbol ?? signal.symbol_raw ?? '—',
      outcome: traded ? 'traded' : 'denied',
      channel: traded ? signal.channel_title : undefined,
      why: traded ? undefined : (refused?.deny_code ?? signal.reject_reason ?? undefined),
      ago: minutesSince(signal.posted_at ?? signal.received_at, now),
    }
  })
}

function minutesSince(iso: string | null, now: number): number {
  if (!iso) return 0
  const then = Date.parse(iso)
  if (Number.isNaN(then)) return 0
  return Math.max(0, Math.round((now - then) / 60_000))
}

/** The equity curve, as the hero chart reads it. Shared with the reports tab. */
export function adaptCurve(report: Report | undefined): { time: number; value: number }[] {
  if (!report) return []
  const points = report.equity.map((point) => ({
    time: Math.floor(Date.parse(point.at) / 1000),
    value: num(point.equity),
  }))
  points.sort((a, b) => a.time - b.time)
  let previous = -Infinity
  for (const point of points) {
    if (point.time <= previous) point.time = previous + 1
    previous = point.time
  }
  return points
}

/** Venue balance samples, for the account-value view. */
export function adaptBalanceCurve(report: Report | undefined): { time: number; value: number }[] {
  if (!report) return []
  return report.balance
    .map((point) => ({ time: Math.floor(Date.parse(point.at) / 1000), value: num(point.total) }))
    .filter((point) => Number.isFinite(point.time))
    .sort((a, b) => a.time - b.time)
}

/** One point per owner-local day, for the daily-result view. */
export function adaptDailyCurve(report: Report | undefined): { time: number; value: number }[] {
  if (!report) return []
  return report.daily
    .map((day) => ({
      time: Math.floor(Date.parse(`${day.day}T12:00:00Z`) / 1000),
      value: num(day.net),
    }))
    .filter((point) => Number.isFinite(point.time))
    .sort((a, b) => a.time - b.time)
}
