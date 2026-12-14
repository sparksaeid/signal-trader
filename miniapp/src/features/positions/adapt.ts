/**
 * Server shapes into the shapes this screen was designed around.
 *
 * **An adapter rather than a rewrite, deliberately.** The view model here was
 * worked out against real cards on a real phone -- what a position card shows,
 * in what order, and what it deliberately leaves out. Rewriting the screen to
 * consume the API's shape directly would put that design decision back up for
 * grabs in every component, and would mean the fixtures and the live data had
 * two different renderings. One conversion, in one file, with tests.
 *
 * **Money is parsed at the boundary and only here.** Every amount crosses the
 * wire as a string because a JSON number is a float in every client that will
 * ever read it. It becomes a `number` at this line and nowhere earlier -- the
 * screen formats and compares, it never settles anything, and the one place
 * that has to be exact is the server.
 *
 * **The mark comes from the live store, not from the trade.** REST never
 * carries a price it had to ask the venue for; the socket pushes them and a
 * stale one is refused. So a card with no fresh price falls back to the entry,
 * which draws the track honestly as "no movement known" rather than inventing
 * one.
 */

import type { Price } from '@/app/prices'
import type { TradeDetail, TradeSummary } from '@/shared/api/types'

export type Bucket = 'open' | 'pending' | 'closed'

export interface AdaptedLeg {
  kind: 'tp' | 'sl'
  index?: number
  price: number
  share: number
  status: 'pending' | 'active' | 'filled' | 'cancelled'
}

export interface AdaptedTrade {
  id: number
  symbol: string
  side: 'long' | 'short'
  bucket: Bucket
  qty: number
  entry: number
  mark: number
  priceSource?: 'last' | 'mark'
  stop: number
  leverage: number
  pnl: number
  pnlPercent: number
  age: number
  trailed: boolean
  protected: boolean
  bracket: 'native' | 'emulated'
  account: string
  channel: string
  /** Which entry rung of its signal this is; 1 for every whole-signal trade. */
  entrySeq: number
  fees: number
  funding: number
  exit?:
    'tp' | 'sl' | 'trailing' | 'manual' | 'liquidation' | 'reconciled' | 'cancelled' | 'expired'
  rMultiple?: number
  legs: AdaptedLeg[]
}

/** The server's fourteen statuses, in the three the segmented control offers. */
const BUCKETS: Record<string, Bucket> = {
  open: 'open',
  scaling_out: 'open',
  closing: 'open',
  protection_failed: 'open',
  emergency_closing: 'open',
  pending: 'pending',
  opening: 'pending',
  closed: 'closed',
  expired: 'closed',
  cancelled: 'closed',
  failed: 'closed',
  denied: 'closed',
  error: 'closed',
}

/**
 * The server's `exit_reason` values, as the card's badges.
 *
 * **The keys were names the server has never sent** -- `take_profit`,
 * `stop_loss`, `trailing_stop` -- while it sends `tp`, `sl` and `trailing_sl`.
 * Only `manual` matched, so a closed trade that hit its targets or its stop had
 * no badge at all, and the one that did show was a cancelled entry labelled
 * "closed by hand". Found on the client's demo account, 2026-09-14. The old
 * spellings stay so an old fixture still reads.
 */
const EXITS: Record<string, AdaptedTrade['exit']> = {
  tp: 'tp',
  sl: 'sl',
  trailing_sl: 'trailing',
  manual: 'manual',
  signal_close: 'manual',
  emergency: 'manual',
  liquidation: 'liquidation',
  reconciled: 'reconciled',
  expired: 'expired',
  take_profit: 'tp',
  stop_loss: 'sl',
  trailing_stop: 'trailing',
}

/** Why it ended -- and for an entry that never filled, that it never began. */
function exitOf(trade: TradeSummary): AdaptedTrade['exit'] {
  if (num(trade.filled_qty) <= 0) {
    if (trade.status === 'cancelled') return 'cancelled'
    if (trade.status === 'expired') return 'expired'
  }
  return trade.exit_reason ? EXITS[trade.exit_reason] : undefined
}

/** A decimal string to a number, for display only. Never for settlement. */
function num(value: string | null | undefined, fallback = 0): number {
  if (value === null || value === undefined || value === '') return fallback
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : fallback
}

/** Minutes since an instant, floored at zero so a clock skew cannot go negative. */
export function minutesSince(iso: string | null): number {
  if (!iso) return 0
  const then = Date.parse(iso)
  if (Number.isNaN(then)) return 0
  return Math.max(0, Math.round((Date.now() - then) / 60_000))
}

export function adaptTrade(trade: TradeSummary, price?: Price): AdaptedTrade {
  const bucket = BUCKETS[trade.status] ?? 'closed'
  // The fill once there is one, the planned entry before that. `avg_entry` on
  // its own is null for a resting order, and the pending card drew "entry 0".
  const entry = num(trade.avg_entry ?? trade.entry_price)
  const stop = num(trade.sl_price)
  // A resting entry has filled nothing; what it will buy is the planned size.
  const filled = num(trade.filled_qty)
  // What is still open, for an open position. It was the filled size, so after
  // closing three quarters of a BTC long the sheet said "size 0.5232" and put
  // the loss at the stop on all of it -- the client's demo account, 2026-09-14.
  const qty =
    bucket === 'pending' && filled <= 0
      ? num(trade.planned_qty)
      : bucket === 'open'
        ? Math.max(0, filled - num(trade.closed_qty))
        : filled

  // A fresh mark or nothing. Falling back to the entry draws the track as "no
  // movement known", which is true; inventing a price would not be. A pending
  // order gets no fallback at all: the socket only prices open positions, and
  // "the market is at the entry" would tell the owner the order is about to fill.
  const mark = price ? num(price.mark, entry) : bucket === 'pending' ? 0 : entry

  // Open positions show the venue's unrealized figure; closed ones show what
  // was actually realized. Never a client-side computation from a price and an
  // entry -- that produces a second answer which disagrees with the exchange on
  // fees and funding, and the exchange's is the one that settled.
  const pnl =
    bucket === 'closed'
      ? num(trade.realized_pnl)
      : price
        ? num(price.unrealizedPnl)
        : num(trade.realized_pnl)

  const notional = entry * qty
  const pnlPercent = notional > 0 ? (pnl / notional) * 100 * trade.leverage : 0

  const legs: AdaptedLeg[] = trade.targets.map((target, index) => ({
    kind: 'tp',
    index: index + 1,
    price: num(target.price),
    // The share the owner planned, from the server. This was an even split on
    // the grounds that only the card used it -- but the sheet prints it, so a
    // 50/30/20 ladder read "33.333%" three times.
    share:
      target.share_pct !== undefined && target.share_pct !== null
        ? num(target.share_pct)
        : trade.targets.length
          ? 100 / trade.targets.length
          : 0,
    status: target.filled ? 'filled' : 'pending',
  }))
  if (stop > 0) {
    legs.push({
      kind: 'sl',
      price: stop,
      share: 100,
      status: trade.sl_confirmed ? 'active' : 'pending',
    })
  }

  return {
    id: trade.trade_id,
    symbol: trade.symbol,
    side: trade.side === 'short' ? 'short' : 'long',
    bucket,
    qty,
    entry,
    mark,
    priceSource: price?.source,
    stop,
    leverage: trade.leverage,
    entrySeq: trade.entry_seq ?? 1,
    pnl,
    pnlPercent,
    age: minutesSince(trade.opened_at ?? trade.updated_at),
    // Trailed means the stop is somewhere other than where it started. The
    // server sends both, so this is a comparison rather than a guess.
    trailed:
      trade.initial_sl_price !== null &&
      trade.sl_price !== null &&
      trade.initial_sl_price !== trade.sl_price,
    protected: trade.sl_confirmed,
    // Nothing in this system emulates a stop; every protective order is one the
    // venue holds. The field stays because the card renders it, and it has
    // exactly one value.
    bracket: 'native',
    account: trade.account_label,
    channel: trade.channel_title ?? '—',
    fees: num(trade.fees_paid),
    // Detail-only. The card does not show it and a zero here is not a claim.
    funding: 0,
    exit: exitOf(trade),
    // R, and only where it means something. A closed trade that recorded no
    // planned risk has no R -- `undefined` rather than zero, because zero reads
    // as "broke even" and this is "we do not know". Nor does an entry that
    // never filled: it drew a "0.0R" bar for a position that did not exist.
    rMultiple:
      bucket === 'closed' && num(trade.planned_risk_usd) > 0 && num(trade.filled_qty) > 0
        ? num(trade.realized_pnl) / num(trade.planned_risk_usd)
        : undefined,
    legs,
  }
}

export function adaptTrades(trades: TradeSummary[], prices: Record<string, Price>): AdaptedTrade[] {
  return trades.map((trade) =>
    adaptTrade(trade, prices[String(trade.trade_id)] ?? prices[trade.symbol]),
  )
}

// ------------------------------------------------------------------ timeline

/**
 * One line in the trade's history.
 *
 * `label` and `detail` are copy *keys*, never sentences: this file runs in both
 * languages and the words live in the catalogue. `vars` carries the numbers
 * they interpolate, already formatted as strings, because the formatter needs
 * the active language and this function does not have one.
 */
export interface TimelineEvent {
  /** Sort key and what the row prints on the right. ISO, from the server. */
  at: string
  label: string
  labelVars?: Record<string, string | number>
  detail?: string
  detailVars?: Record<string, string | number>
  /**
   * A detail whose words are the *server's*, looked up in `/meta/enums`.
   *
   * Separate from `detail` because there is no sentence to write: an exit
   * reason is already a phrase in both languages in `notifications/labels.py`,
   * and a copy key holding nothing but `{{reason}}` would be a second place to
   * maintain for no words of its own.
   */
  detailEnum?: { table: string; value: string }
  tone?: 'neutral' | 'long' | 'short'
}

/** Prices keep Latin digits everywhere in this app; localised at the edge. */
function price(value: string | null | undefined): string {
  const parsed = num(value)
  return parsed === 0 ? '' : String(parsed)
}

/**
 * The trade's history, from the rows the server already has.
 *
 * **Nothing here is inferred.** Every line comes from a row with its own
 * timestamp -- an order was written, a fill arrived, a leg was hit, the position
 * opened or closed. A timeline that interpolated the steps in between would be
 * telling a story rather than reporting one, and this screen is opened when
 * somebody has stopped trusting the story.
 *
 * **Ordering is by time, and ties keep insertion order.** An entry order and
 * its fill can share a second on a market order; showing the fill first would
 * suggest the position opened before it was asked for.
 *
 * The stop is the exception worth naming: `sl_confirmed` says the venue is
 * holding it, but nothing records *when* it started doing so, so there is no
 * honest timestamp for "stop settled" and the line is not invented. The sheet
 * shows that state as a badge, where it belongs, rather than as history.
 */
export function buildTimeline(detail: TradeDetail | undefined): TimelineEvent[] {
  if (!detail) return []
  const events: TimelineEvent[] = []

  for (const order of detail.orders) {
    events.push({
      at: order.created_at,
      // The purpose, not the mechanism: "entry" and "close" are both `market`.
      label: 'orderPlaced',
      labelVars: { purpose: order.purpose },
      detail: order.price ? 'atPrice' : undefined,
      detailVars: order.price ? { price: price(order.price) } : undefined,
      tone: 'neutral',
    })
  }

  for (const fill of detail.fills) {
    events.push({
      at: fill.filled_at,
      label: 'filled',
      detail: 'fillDetail',
      detailVars: { price: price(fill.price), qty: String(num(fill.qty)) },
      tone: 'neutral',
    })
  }

  for (const leg of detail.legs) {
    if (leg.status !== 'filled' || !leg.hit_at) continue
    const realized = num(leg.realized_pnl)
    events.push({
      at: leg.hit_at,
      label: leg.kind === 'sl' ? 'stopHit' : 'targetHit',
      labelVars: { n: leg.leg_index },
      detail: leg.target_price ? 'atPrice' : undefined,
      detailVars: leg.target_price ? { price: price(leg.target_price) } : undefined,
      // A stop is not automatically a loss and a target is not automatically a
      // gain -- a stop moved to break-even is neither. The realized figure the
      // exchange settled decides the colour, and zero stays neutral.
      tone: realized > 0 ? 'long' : realized < 0 ? 'short' : 'neutral',
    })
  }

  if (detail.opened_at) {
    events.push({ at: detail.opened_at, label: 'opened', tone: 'neutral' })
  }
  if (detail.closed_at) {
    events.push({
      at: detail.closed_at,
      label: 'closed',
      // The server's own vocabulary for why.
      detailEnum: detail.exit_reason
        ? { table: 'exit_reason', value: detail.exit_reason }
        : undefined,
      tone:
        num(detail.realized_pnl) > 0 ? 'long' : num(detail.realized_pnl) < 0 ? 'short' : 'neutral',
    })
  }

  // Stable: `sort` is required to be stable in every engine this ships to, so
  // rows that share a timestamp stay in the order they were pushed above.
  return events.sort((a, b) => Date.parse(a.at) - Date.parse(b.at))
}
