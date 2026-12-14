/**
 * Live prices, kept out of the query cache on purpose.
 *
 * **A price frame must never trigger a refetch.** They arrive up to four times
 * a second; routing them through TanStack's invalidation would mean four
 * `/trades` requests a second per symbol, which is a refetch storm dressed up
 * as a live feed. So prices live in their own store and a card reads them
 * beside its query data rather than through it.
 *
 * **Nothing derived is stored.** The mark and the venue's unrealized P&L arrive
 * together in one frame and are kept as they came. Computing a P&L on the
 * client from a price and an entry would produce a second answer that disagrees
 * with the exchange's on fees, funding and the mark method -- and the
 * exchange's is the one that settles.
 *
 * **Staleness is the caller's to check, and `at` is why.** A socket that
 * quietly dies leaves the last price sitting here looking current. The
 * subscriber marks the connection offline, and a card showing a price older
 * than the cutoff should show nothing rather than a number somebody would act
 * on.
 */

import { create } from 'zustand'

/** Matches `FRESH_SECONDS` in `src/trading/marks.py`. */
export const FRESH_MS = 20_000

export interface Price {
  symbol: string
  /** The position this frame belongs to, when it is a position frame. */
  tradeId?: number | null
  /** Compatibility name: this is the price the card should draw. */
  mark: string
  /** The server says whether the displayed value is a last trade or mark fallback. */
  source?: 'last' | 'mark'
  last?: string | null
  venueMark?: string | null
  unrealizedPnl: string | null
  /** Epoch milliseconds, from this device's clock. */
  at: number
}

interface PriceState {
  prices: Record<string, Price>
  record: (price: Omit<Price, 'at'>) => void
}

export const usePrices = create<PriceState>((set) => ({
  prices: {},
  record: (price) =>
    set((state) => {
      // A position frame is keyed by its trade id: two positions in one symbol
      // are two different open results, and the last one must not overwrite
      // the other card. A pending entry has no trade id and stays by symbol.
      const key = price.tradeId != null ? String(price.tradeId) : price.symbol
      return { prices: { ...state.prices, [key]: { ...price, at: Date.now() } } }
    }),
}))

/**
 * One symbol's price, or `undefined` if nothing recent has arrived.
 *
 * Refusing to answer rather than returning a stale value with a flag: a flag is
 * something a caller can fail to read, and the failure it permits is a
 * four-minute-old price rendered as live.
 */
export function usePrice(symbol: string | null | undefined): Price | undefined {
  return usePrices((state) => {
    if (!symbol) return undefined
    const price = state.prices[symbol]
    if (!price || Date.now() - price.at > FRESH_MS) return undefined
    return price
  })
}
