/**
 * The price store, and the one rule that keeps it honest.
 *
 * A live price is the only number on these screens that arrives faster than the
 * owner can read it, which makes it the only one where "slightly old" is
 * invisible. So the store refuses to answer with a stale value rather than
 * returning it with a flag beside it -- a flag is something a caller can forget
 * to check, and the failure it permits is a four-minute-old price rendered as
 * live, which is the number somebody closes a position against.
 */

import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { FRESH_MS, usePrice, usePrices } from '@/app/prices'

beforeEach(() => {
  usePrices.setState({ prices: {} })
})

afterEach(() => {
  vi.useRealTimers()
})

describe('the price store', () => {
  it('keeps the newest per symbol', () => {
    act(() => {
      usePrices.getState().record({ symbol: 'BTC/USDT:USDT', mark: '70000', unrealizedPnl: '5' })
      usePrices.getState().record({ symbol: 'BTC/USDT:USDT', mark: '70500', unrealizedPnl: '9' })
    })

    const { result } = renderHook(() => usePrice('BTC/USDT:USDT'))
    expect(result.current?.mark).toBe('70500')
  })

  it('keeps symbols apart', () => {
    act(() => {
      usePrices.getState().record({ symbol: 'BTC/USDT:USDT', mark: '70000', unrealizedPnl: null })
      usePrices.getState().record({ symbol: 'ETH/USDT:USDT', mark: '3000', unrealizedPnl: null })
    })

    const { result } = renderHook(() => usePrice('ETH/USDT:USDT'))
    expect(result.current?.mark).toBe('3000')
  })

  it('keys a position frame by its trade id, not its symbol', () => {
    act(() => {
      usePrices.getState().record({
        symbol: 'EURAUD',
        tradeId: 103,
        mark: '1.65552',
        unrealizedPnl: '7.39',
      })
      usePrices.getState().record({
        symbol: 'EURAUD',
        tradeId: 115,
        mark: '1.65552',
        unrealizedPnl: '-5.41',
      })
    })

    const { result: first } = renderHook(() => usePrice('103'))
    const { result: second } = renderHook(() => usePrice('115'))
    expect(first.current?.unrealizedPnl).toBe('7.39')
    expect(second.current?.unrealizedPnl).toBe('-5.41')
  })

  it('answers nothing for a symbol it has never seen', () => {
    const { result } = renderHook(() => usePrice('SOL/USDT:USDT'))
    expect(result.current).toBeUndefined()
  })

  it('answers nothing for a null symbol', () => {
    // A card rendering before its trade has loaded asks with nothing.
    const { result } = renderHook(() => usePrice(null))
    expect(result.current).toBeUndefined()
  })

  it('refuses a stale price rather than flagging it', () => {
    vi.useFakeTimers()
    act(() => {
      usePrices.getState().record({ symbol: 'BTC/USDT:USDT', mark: '70000', unrealizedPnl: '5' })
    })

    const fresh = renderHook(() => usePrice('BTC/USDT:USDT'))
    expect(fresh.result.current?.mark).toBe('70000')

    act(() => {
      vi.advanceTimersByTime(FRESH_MS + 1_000)
    })

    const stale = renderHook(() => usePrice('BTC/USDT:USDT'))
    expect(stale.result.current).toBeUndefined()
  })

  it('a fresh push revives a symbol that had gone stale', () => {
    vi.useFakeTimers()
    act(() => {
      usePrices.getState().record({ symbol: 'BTC/USDT:USDT', mark: '70000', unrealizedPnl: null })
      vi.advanceTimersByTime(FRESH_MS + 1_000)
    })
    expect(renderHook(() => usePrice('BTC/USDT:USDT')).result.current).toBeUndefined()

    act(() => {
      usePrices.getState().record({ symbol: 'BTC/USDT:USDT', mark: '71000', unrealizedPnl: null })
    })
    expect(renderHook(() => usePrice('BTC/USDT:USDT')).result.current?.mark).toBe('71000')
  })

  it('stores the exchange profit rather than computing one', () => {
    // Computing P&L on the client from a price and an entry produces a second
    // answer that disagrees with the exchange on fees, funding and the mark
    // method -- and the exchange's is the one that settles.
    act(() => {
      usePrices.getState().record({ symbol: 'BTC/USDT:USDT', mark: '70500', unrealizedPnl: '41.2' })
    })

    const { result } = renderHook(() => usePrice('BTC/USDT:USDT'))
    expect(result.current?.unrealizedPnl).toBe('41.2')
  })

  it('carries a null profit when the venue sent none', () => {
    act(() => {
      usePrices.getState().record({ symbol: 'BTC/USDT:USDT', mark: '70500', unrealizedPnl: null })
    })

    const { result } = renderHook(() => usePrice('BTC/USDT:USDT'))
    expect(result.current?.mark).toBe('70500')
    expect(result.current?.unrealizedPnl).toBeNull()
  })

  it('agrees with the server about what counts as fresh', () => {
    // `FRESH_SECONDS` in src/trading/marks.py. If the two drift, the server
    // sends a mark the client immediately discards, or the client shows one the
    // server would already have refused.
    expect(FRESH_MS).toBe(20_000)
  })
})
