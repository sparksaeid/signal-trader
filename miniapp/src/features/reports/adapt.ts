/**
 * The server's report into what this screen draws.
 *
 * **The screen keeps computing its own statistics, and that is deliberate.** It
 * derives expectancy, profit factor and the R distribution from the closed
 * rows -- which the server also has and could have sent. Two things follow from
 * leaving that where it is: the numbers on screen provably come from the rows
 * shown beside them, so a reader can check one against the other; and changing
 * how expectancy is defined is a change in one file rather than a deploy.
 *
 * What only the server can do, it does: the window in the owner's timezone, the
 * equity curve, the breakdowns, and drawdown on the running total.
 *
 * **A trade with no recorded risk has no R, and is still counted.** It appears
 * in net and in the win rate because it really happened; it is left out of the
 * distribution because a missing R is not a zero one. Dropping the row entirely
 * would make the histogram and the totals disagree, which is worse than a
 * histogram with one fewer bar.
 */

import type { Report } from '@/shared/api/types'

export type Exit = 'tp' | 'sl' | 'trailing' | 'manual' | 'liquidation' | 'reconciled' | 'expired'

export interface AdaptedClosed {
  channel: string
  symbol: string
  r: number
  /** After fees, as the server sends it. */
  net: number
  exit: Exit
  mode: 'trading' | 'monitoring'
}

/**
 * The server's `exit_reason` values.
 *
 * **The keys were names the server has never sent** -- `take_profit`,
 * `stop_loss`, `trailing_stop` -- the same mistake the positions tab had. Every
 * exit fell through to "manual", so the client's report said both of its closed
 * trades were closed by hand: one had hit its stop and one its targets. Found on
 * the client's demo account, 2026-09-14.
 */
const EXITS: Record<string, Exit> = {
  tp: 'tp',
  sl: 'sl',
  trailing_sl: 'trailing',
  manual: 'manual',
  signal_close: 'manual',
  emergency: 'manual',
  liquidation: 'liquidation',
  reconciled: 'reconciled',
  expired: 'expired',
}

function exitOf(value: string | null): Exit {
  return (value && EXITS[value]) || 'manual'
}

/** The order the exits bar draws them in: the good ends, the neutral, the bad. */
const EXIT_ORDER: readonly Exit[] = [
  'tp',
  'trailing',
  'manual',
  'reconciled',
  'expired',
  'liquidation',
  'sl',
]

/**
 * How the window's trades ended.
 *
 * Over every closed row, with an R or without: the percentages are shares of the
 * trade count in the header, and a trade with no recorded risk still ended
 * somehow.
 */
export function adaptExits(report: Report | undefined): { exit: Exit; n: number }[] {
  if (!report) return []
  const tally = new Map<Exit, number>()
  for (const row of report.closed) {
    const exit = exitOf(row.exit)
    tally.set(exit, (tally.get(exit) ?? 0) + 1)
  }
  return EXIT_ORDER.map((exit) => ({ exit, n: tally.get(exit) ?? 0 })).filter(
    (entry) => entry.n > 0,
  )
}

function num(value: string | null | undefined, fallback = 0): number {
  if (value === null || value === undefined || value === '') return fallback
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : fallback
}

/**
 * The rows the distribution is drawn from.
 *
 * Only those with an R. See the note above: the others are still in the totals.
 */
export function adaptClosed(report: Report | undefined): AdaptedClosed[] {
  if (!report) return []
  return report.closed
    .filter((row) => row.r !== null)
    .map((row) => ({
      channel: row.channel,
      symbol: row.symbol,
      r: num(row.r),
      net: num(row.net),
      exit: exitOf(row.exit),
      // Every row here traded, or it would not have closed. The distinction the
      // screen draws with this is between channels the owner watches and
      // channels that act -- which for a *closed trade* is always the second.
      mode: 'trading',
    }))
}

export interface AdaptedPoint {
  /** Unix seconds, which is what the chart library wants. */
  time: number
  value: number
}

/**
 * The equity curve, as the chart reads it.
 *
 * Real timestamps rather than evenly spaced steps. A curve drawn on an even
 * axis makes a quiet fortnight look identical to a busy afternoon, and the
 * shape of the gap is part of what a person is reading.
 */
export function adaptCurve(report: Report | undefined): AdaptedPoint[] {
  if (!report) return []
  const points = report.equity.map((point) => ({
    time: Math.floor(Date.parse(point.at) / 1000),
    value: num(point.equity),
  }))

  // The chart refuses duplicate or unsorted timestamps. Two trades closing in
  // the same second is ordinary, so the later one is nudged a second rather
  // than dropped -- losing a point would understate the curve.
  points.sort((a, b) => a.time - b.time)
  let previous = -Infinity
  for (const point of points) {
    if (point.time <= previous) point.time = previous + 1
    previous = point.time
  }
  return points
}

export interface AdaptedCosts {
  fees: number
  funding: number
}

export function adaptCosts(report: Report | undefined): AdaptedCosts {
  return {
    fees: num(report?.fees),
    // Funding is per position and is not aggregated by the report; a zero here
    // is "not summarised", not "none was paid". It is shown only alongside fees,
    // where the honest reading is that fees are the part we can total.
    funding: 0,
  }
}
