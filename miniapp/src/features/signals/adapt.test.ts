/**
 * Server shapes into what a signal card renders.
 *
 * The property under test is mostly about *not* deciding things here: a deny
 * reason stays a code, an unmapped symbol still shows what the message said,
 * and an outcome is per account because a signal genuinely has several.
 */

import { describe, expect, it } from 'vitest'

import { adaptSignal, adaptSignals } from '@/features/signals/adapt'
import type { SignalSummary } from '@/shared/api/types'

function summary(overrides: Partial<SignalSummary> = {}): SignalSummary {
  return {
    signal_id: 1,
    raw_message_id: 10,
    channel_id: 2,
    channel_title: 'Test Signals',
    signal_type: 'open',
    symbol: 'BTC/USDT:USDT',
    symbol_raw: 'BTC',
    side: 'long',
    entry_type: 'limit',
    stop_loss: '68000',
    leverage_hint: 5,
    // One list, two kinds. This is the shape the server sends; the fixture
    // used to carry take-profits only, which is why an adapter that never
    // filled `entries` looked correct here for as long as it existed.
    targets: [
      { seq: 1, kind: 'entry', price: '70000', price_hi: null },
      { seq: 1, kind: 'tp', price: '72000', price_hi: null },
      { seq: 2, kind: 'tp', price: '74000', price_hi: null },
    ],
    confidence: '0.92',
    parser: 'llm',
    language: 'fa',
    reject_reason: null,
    route_denial_code: null,
    route_denial_detail: null,
    raw_text: 'BTC LONG entry 70000 sl 68000',
    posted_at: new Date(Date.now() - 12 * 60_000).toISOString(),
    received_at: new Date().toISOString(),
    outcomes: [],
    ...overrides,
  }
}

describe('the symbol', () => {
  it('prefers the venue display symbol over the canonical one', () => {
    expect(
      adaptSignal(summary({ symbol: 'XAU/USDT:USDT', symbol_display: 'XAUUSD' })).symbol,
    ).toBe('XAUUSD')
  })

  it('falls back to the canonical one when no display symbol is sent', () => {
    expect(adaptSignal(summary()).symbol).toBe('BTC/USDT:USDT')
  })

  it('falls back to what the message actually said', () => {
    // A signal naming a coin the parser could not map is exactly what somebody
    // opened this screen to look at. A blank would hide it.
    expect(adaptSignal(summary({ symbol: null, symbol_raw: 'PEPE' })).symbol).toBe('PEPE')
  })

  it('shows a dash rather than an empty string when there is neither', () => {
    expect(adaptSignal(summary({ symbol: null, symbol_raw: null })).symbol).toBe('—')
  })
})

describe('outcomes', () => {
  it('are per account, because one signal genuinely has several', () => {
    const signal = adaptSignal(
      summary({
        outcomes: [
          {
            account_id: 1,
            account_label: 'bingx-testnet',
            trade_id: 1,
            status: 'open',
            deny_code: null,
            deny_details: null,
            filled_qty: null,
            avg_entry: null,
          },
          {
            account_id: 2,
            account_label: 'bingx-live',
            trade_id: 2,
            status: 'denied',
            deny_code: 'kill_switch',
            deny_details: null,
            filled_qty: null,
            avg_entry: null,
          },
        ],
      }),
    )
    expect(signal.routing.map((r) => r.outcome)).toEqual(['traded', 'denied'])
    expect(signal.routing.map((r) => r.account)).toEqual(['bingx-testnet', 'bingx-live'])
  })

  it('keeps a deny reason as a code, never as a sentence', () => {
    // `/meta/enums` has the words, in both languages. A sentence baked in here
    // could only ever answer in one of them.
    const [route] = adaptSignal(
      summary({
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
    ).routing
    expect(route.reason).toBe('max_total_notional')
  })

  it.each([
    ['open', 'traded'],
    ['closed', 'traded'],
    // A resting entry has not traded yet, and one that ended unfilled never did.
    ['pending', 'waiting'],
    ['opening', 'waiting'],
    ['expired', 'expired'],
    ['cancelled', 'expired'],
    ['denied', 'denied'],
    ['failed', 'denied'],
  ])('reads %s as %s', (status, outcome) => {
    const [route] = adaptSignal(
      summary({
        outcomes: [
          {
            account_id: 1,
            account_label: 'a',
            trade_id: 1,
            status,
            deny_code: null,
            deny_details: null,
            filled_qty: null,
            avg_entry: null,
          },
        ],
      }),
    ).routing
    expect(route.outcome).toBe(outcome)
  })

  it('is an empty list for a signal nothing acted on', () => {
    // Monitoring-only channels produce these constantly, and they are not a
    // failure -- the card shows the parse and no verdict.
    expect(adaptSignal(summary()).routing).toEqual([])
  })
})

describe('the parse', () => {
  it('carries the targets in order', () => {
    expect(adaptSignal(summary()).targets).toEqual([72000, 74000])
  })

  it('carries the raw text, because that is what a wrong parse is judged against', () => {
    expect(adaptSignal(summary()).raw).toContain('BTC LONG')
  })

  it('maps the server parser names to the ones the badge renders', () => {
    expect(adaptSignal(summary({ parser: 'regex' })).parser).toBe('pattern')
    expect(adaptSignal(summary({ parser: 'llm' })).parser).toBe('llm')
  })

  it('reads confidence as a number without losing it', () => {
    expect(adaptSignal(summary({ confidence: '0.92' })).confidence).toBe(0.92)
  })

  it('has no leverage when the message named none', () => {
    expect(adaptSignal(summary({ leverage_hint: null })).leverage).toBeUndefined()
  })

  it('keeps requested leverage separate from what the profile actually applied', () => {
    const adapted = adaptSignal(
      summary({
        leverage_hint: 50,
        outcomes: [
          {
            account_id: 1,
            account_label: 'demo',
            trade_id: 7,
            status: 'pending',
            deny_code: null,
            deny_details: null,
            applied_leverage: 10,
            filled_qty: null,
            avg_entry: null,
          },
        ],
      }),
    )

    expect(adapted.leverage).toBe(50)
    expect(adapted.routing[0].leverage).toBe(10)
  })
})

describe('age', () => {
  it('counts from when the channel posted, not when we read it', () => {
    // A message we picked up late is not a fresh signal, and showing it as one
    // is how a stale entry gets taken.
    expect(adaptSignal(summary()).ago).toBeGreaterThanOrEqual(11)
  })

  it('falls back to when it arrived', () => {
    expect(adaptSignal(summary({ posted_at: null })).ago).toBe(0)
  })
})

describe('adapting a list', () => {
  it('keeps every row', () => {
    expect(adaptSignals([summary(), summary({ signal_id: 2 })])).toHaveLength(2)
  })
})

describe('what a refusal explains', () => {
  it('carries the numbers behind a cap that was hit', () => {
    // The card had a slot for this and the adapter never filled it, so both the
    // field and its copy were dead code. "The cap is reached" and "950 of 1000"
    // send the owner to different actions.
    const [route] = adaptSignal(
      summary({
        outcomes: [
          {
            account_id: 1,
            account_label: 'bingx-testnet',
            trade_id: null,
            status: 'denied',
            deny_code: 'max_total_notional',
            deny_details: { used: '950', cap: '1000' },
            deny_explanation: 'The risk is 11%, above this profile’s 3% ceiling.',
            filled_qty: null,
            avg_entry: null,
          },
        ],
      }),
    ).routing

    expect(route.outcome).toBe('denied')
    expect(route.limit).toEqual({ used: 950, cap: 1000 })
    expect(route.explanation).toBe('The risk is 11%, above this profile’s 3% ceiling.')
  })

  it('says nothing when the details are not a cap', () => {
    // `deny_details` is written by whichever gate refused and its keys vary by
    // rule. Rendering whatever happens to be there would put raw field names on
    // the owner's screen.
    const [route] = adaptSignal(
      summary({
        outcomes: [
          {
            account_id: 1,
            account_label: 'bingx-testnet',
            trade_id: null,
            status: 'denied',
            deny_code: 'symbol_blocked',
            deny_details: { symbol: 'DOGE/USDT:USDT' },
            filled_qty: null,
            avg_entry: null,
          },
        ],
      }),
    ).routing

    expect(route.limit).toBeUndefined()
  })

  it('shows what was placed on a row that traded, and not on one that did not', () => {
    const traded = adaptSignal(
      summary({
        outcomes: [
          {
            account_id: 1,
            account_label: 'bingx-testnet',
            trade_id: 7,
            status: 'open',
            deny_code: null,
            deny_details: null,
            filled_qty: '0.1',
            avg_entry: '70000',
          },
        ],
      }),
    ).routing[0]

    expect(traded.size).toBe('0.1')
    expect(traded.entry).toBe('70000')
  })
})

describe('entries and take-profits are one list on the wire', () => {
  /**
   * **Every signal on the screen said "geometry invalid".** Not some -- every
   * one, whatever its numbers.
   *
   * `adaptSignal` returned a hardcoded `entries: []`, under a comment claiming
   * the pipeline did not parse entries as a list yet. It does: they arrive in
   * `targets`, tagged `kind: 'entry'`, alongside the take-profits. So the card
   * passed `entries[0]` -- `undefined` -- to `SignalGeometry` as the entry
   * price, `(entry - stop) / entry` came out `NaN`, `NaN > 0` is false, and the
   * component correctly reported that it had no geometry to draw. The chart was
   * right; the data handed to it was empty.
   *
   * The same line had a second bug hiding behind the first: `targets` mapped
   * *every* row, so the entry price was also being drawn as a take-profit.
   */

  it('fills the entries from the rows tagged as entries', () => {
    expect(adaptSignal(summary()).entries).toEqual([70000])
  })

  it('keeps the entry out of the take-profits', () => {
    // The reward leg is measured off these. An entry counted as a target is a
    // rung at zero percent reward, which drags the ratio toward nothing.
    expect(adaptSignal(summary()).targets).toEqual([72000, 74000])
  })

  it('gives a market signal no entry rather than a wrong one', () => {
    // No entry row is a real shape -- a market order has no entry price. An
    // empty list is honest; inventing one from a take-profit would not be.
    const market = summary({
      entry_type: 'market',
      targets: [
        { seq: 1, kind: 'tp', price: '72000', price_hi: null },
        { seq: 2, kind: 'tp', price: '74000', price_hi: null },
      ],
    })
    expect(adaptSignal(market).entries).toEqual([])
    expect(adaptSignal(market).entryType).toBe('market')
    expect(adaptSignal(market).targets).toEqual([72000, 74000])
  })

  it('keeps a ladder of entries in the order the channel gave them', () => {
    const ladder = summary({
      targets: [
        { seq: 1, kind: 'entry', price: '70000', price_hi: null },
        { seq: 2, kind: 'entry', price: '69500', price_hi: null },
        { seq: 1, kind: 'tp', price: '72000', price_hi: null },
      ],
    })
    expect(adaptSignal(ladder).entries).toEqual([70000, 69500])
  })
})

describe('entries and take-profits arrive in one list', () => {
  /**
   * **Every signal on the screen said its geometry was invalid.** Not some --
   * every one, whatever its numbers, on the client's own account.
   *
   * `adaptSignal` returned a hardcoded `entries: []` under a comment claiming
   * the pipeline did not parse entries as a list yet. It does: they are in
   * `targets`, tagged `kind: 'entry'`, beside the take-profits. So the card
   * passed `entries[0]` -- `undefined` -- to `SignalGeometry`, `(entry - stop)
   * / entry` came out `NaN`, `NaN > 0` is false, and the component correctly
   * reported it had nothing to draw. The simulate sheet reads the same field
   * and refused to plan anything either.
   *
   * The fixture is why no test saw it: it carried take-profits only, so an
   * adapter that never filled `entries` looked right.
   */

  it('fills the entries from the rows tagged as entries', () => {
    expect(adaptSignal(summary()).entries).toEqual([70000])
  })

  it('keeps the entry out of the take-profits', () => {
    // The reward leg is measured off these. An entry counted as a target is a
    // rung at zero percent reward, dragging the ratio toward nothing.
    expect(adaptSignal(summary()).targets).toEqual([72000, 74000])
  })

  it('gives a market signal no entry rather than a wrong one', () => {
    // A market order genuinely has no entry price. An empty list is honest;
    // borrowing a take-profit to fill the slot would not be.
    const market = summary({
      entry_type: 'market',
      targets: [
        { seq: 1, kind: 'tp', price: '72000', price_hi: null },
        { seq: 2, kind: 'tp', price: '74000', price_hi: null },
      ],
    })
    expect(adaptSignal(market).entries).toEqual([])
    expect(adaptSignal(market).targets).toEqual([72000, 74000])
  })

  it('puts a ladder of entries in seq order, whatever order the rows came in', () => {
    // `seq` is the ladder: rung one is nearest the market and carries the most
    // size. Trusting the array's order would put the weight on the wrong rung.
    const ladder = summary({
      targets: [
        { seq: 2, kind: 'entry', price: '69500', price_hi: null },
        { seq: 1, kind: 'entry', price: '70000', price_hi: null },
        { seq: 1, kind: 'tp', price: '72000', price_hi: null },
      ],
    })
    expect(adaptSignal(ladder).entries).toEqual([70000, 69500])
  })
})
