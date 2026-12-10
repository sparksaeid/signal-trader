/**
 * Server shapes into what a signal card renders.
 *
 * The same arrangement as the positions adapter and for the same reason: the
 * screen's view model is a design decision, and converting to it once here
 * keeps that decision in one place.
 *
 * **A deny reason stays a code.** The server sends the machine name; the words
 * for it come from `/meta/enums`, in both languages, so the client holds no
 * copy of the vocabulary. An adapter that turned a code into a sentence here
 * would be the second catalogue this project has spent three phases avoiding --
 * and it could only ever answer in one language.
 *
 * **An outcome is per account, because a signal genuinely has several.** One
 * message routed to two accounts can be traded on one and refused on the other,
 * and the card shows both. A single "traded" flag would be a lie on at least
 * one of them.
 */

import type { SignalSummary } from '@/shared/api/types'

/**
 * Four, not two. `traded` used to cover every status that was not a refusal, so
 * an entry still resting at the venue said "traded", and one that was cancelled
 * or expired before a single contract filled went on saying "traded" for ever --
 * with "0 at —" under it.
 */
export type Outcome = 'traded' | 'waiting' | 'expired' | 'denied'

export interface AdaptedRouting {
  account: string
  outcome: Outcome
  /** The deny *code*. The sentence for it comes from `/meta/enums`. */
  reason?: string
  /** The server's localised, value-aware explanation when one is available. */
  explanation?: string
  /**
   * How far off the refusal was, when the gate recorded it.
   *
   * Only the cap-shaped refusals carry a pair worth showing, so this is
   * `{used, cap}` or nothing. The screen had a slot for it and the adapter
   * never filled it, which made both the field and its copy dead code.
   */
  limit?: { used: number; cap: number }
  /** What was actually placed, on a row that traded. */
  leverage?: number
  size?: string
  entry?: string
}

export interface AdaptedSignal {
  id: number
  channel: string
  symbol: string
  side: 'long' | 'short'
  entryType: 'market' | 'limit'
  entries: number[]
  stop: number
  targets: number[]
  leverage?: number
  parser: 'pattern' | 'llm' | 'hybrid'
  confidence: number
  ago: number
  raw: string
  routing: AdaptedRouting[]
  /**
   * Why it reached no account, when it reached none.
   *
   * Only meaningful alongside an empty `routing`: a signal that traded or was
   * refused per account has outcomes, and those carry their own reasons.
   */
  unrouted?: string
  /**
   * Why there is no signal here at all -- the *parse* was refused.
   *
   * The third of the three refusals, and the one that was on the wire and read
   * by nobody. It outranks the other two: a message that was never read has no
   * numbers, no route and no outcome, so `unrouted` and the per-account rows
   * are empty for a reason that has nothing to do with routing.
   *
   * This is what the card was missing. With no entry, no stop and no targets,
   * `SignalGeometry` was handed three zeroes and reported that the signal's
   * geometry was invalid -- so a model outage rendered as "your signal is
   * malformed", on every card, in the owner's language.
   */
  rejected?: string
}

/** Statuses that mean the signal actually became a position on that account. */
const TRADED = new Set([
  'open',
  'opening',
  'pending',
  'scaling_out',
  'closing',
  'closed',
  'protection_failed',
  'emergency_closing',
])

/** An entry is at the venue and nothing has filled yet. */
const WAITING = new Set(['pending', 'opening'])

/** It ended before a single contract filled -- cancelled, or out of time. */
const ENDED_UNFILLED = new Set(['expired', 'cancelled'])

const PARSERS: Record<string, AdaptedSignal['parser']> = {
  regex: 'pattern',
  llm: 'llm',
}

function num(value: string | null | undefined, fallback = 0): number {
  if (value === null || value === undefined || value === '') return fallback
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : fallback
}

function minutesSince(iso: string | null): number {
  if (!iso) return 0
  const then = Date.parse(iso)
  if (Number.isNaN(then)) return 0
  return Math.max(0, Math.round((Date.now() - then) / 60_000))
}

/**
 * The prices of one kind, in the order the channel gave them.
 *
 * Sorted by `seq` rather than trusting the array's order: `seq` is what the
 * parser numbered them with, and for entries the order is the ladder -- rung one
 * is the one nearest the market and the one the size is weighted toward.
 */
function pricesOfKind(signal: SignalSummary, kind: 'entry' | 'tp'): number[] {
  return signal.targets
    .filter((target) => target.kind === kind)
    .sort((a, b) => a.seq - b.seq)
    .map((target) => num(target.price))
}

export function adaptSignal(signal: SignalSummary): AdaptedSignal {
  return {
    id: signal.signal_id,
    channel: signal.channel_title,
    // The venue's spelling when the API resolved one -- XAUUSD on a broker,
    // XAU/USDT on a crypto venue -- then the canonical symbol, then whatever the
    // message actually said. Showing a blank for a signal that named a coin we
    // could not map is hiding the very thing somebody opened this screen to see.
    symbol: signal.symbol_display ?? signal.symbol ?? signal.symbol_raw ?? '—',
    side: signal.side === 'short' ? 'short' : 'long',
    entryType: signal.entry_type === 'market' ? 'market' : 'limit',
    // **Entries and take-profits arrive in one list, told apart by `kind`.**
    //
    // This said `entries: []`, under a comment claiming the pipeline did not
    // parse entries as a list yet. It does, and it did: they are right here in
    // `signal.targets` tagged `entry`, next to the take-profits. So every card
    // handed `entries[0]` -- `undefined` -- to `SignalGeometry` as the entry
    // price, `(entry - stop) / entry` was `NaN`, `NaN > 0` is false, and every
    // signal on the screen reported that its geometry was invalid. The chart was
    // right; what it was given was empty. The simulate sheet reads the same
    // field and so refused to plan anything either.
    //
    // The same line had a second fault behind the first: `targets` mapped every
    // row, so the entry price was also drawn as a take-profit -- a rung at zero
    // percent reward, dragging the ratio toward nothing.
    entries: pricesOfKind(signal, 'entry'),
    stop: num(signal.stop_loss),
    targets: pricesOfKind(signal, 'tp'),
    leverage: signal.leverage_hint ?? undefined,
    parser: PARSERS[signal.parser] ?? 'llm',
    confidence: num(signal.confidence),
    ago: minutesSince(signal.posted_at ?? signal.received_at),
    raw: signal.raw_text ?? '',
    unrouted: signal.route_denial_code ?? undefined,
    rejected: signal.reject_reason ?? undefined,
    routing: signal.outcomes.map((outcome) => {
      const filled = num(outcome.filled_qty) > 0
      const result: Outcome = filled
        ? 'traded'
        : WAITING.has(outcome.status)
          ? 'waiting'
          : ENDED_UNFILLED.has(outcome.status)
            ? 'expired'
            : TRADED.has(outcome.status)
              ? 'traded'
              : 'denied'
      return {
        account: outcome.account_label,
        outcome: result,
        // The code, never the sentence. `/meta/enums` has the words.
        reason: outcome.deny_code ?? undefined,
        explanation: outcome.deny_explanation ?? undefined,
        limit: limitFrom(outcome.deny_details),
        leverage: outcome.applied_leverage ?? undefined,
        // Only what actually filled. "0 at —" under a resting entry read as a
        // trade of nothing at no price.
        size: filled ? (outcome.filled_qty ?? undefined) : undefined,
        entry: filled ? (outcome.avg_entry ?? undefined) : undefined,
      }
    }),
  }
}

export function adaptSignals(signals: SignalSummary[]): AdaptedSignal[] {
  return signals.map(adaptSignal)
}

/**
 * The `{used, cap}` pair out of a refusal's details, when there is one.
 *
 * `deny_details` is written by whichever gate refused and its keys vary by
 * rule, so anything that is not this shape is left alone rather than guessed
 * at. The alternative -- rendering whatever keys happen to be there -- puts raw
 * field names on the owner's screen.
 */
function limitFrom(
  details: Record<string, unknown> | null | undefined,
): { used: number; cap: number } | undefined {
  if (!details) return undefined
  const used = Number(details.used)
  const cap = Number(details.cap)
  if (!Number.isFinite(used) || !Number.isFinite(cap)) return undefined
  return { used, cap }
}
