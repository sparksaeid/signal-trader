/**
 * The panel whose entire job is to say whether the bot can trade.
 *
 * It shipped as nine constants: a database that was always `ok`, a live venue
 * always `warn`, an LLM always `unknown`. On a box with no master key it would
 * have shown green -- which is the one failure mode a readiness panel must not
 * have, because it is the screen somebody opens precisely when they have
 * stopped trusting the rest.
 */

import { describe, expect, it } from 'vitest'

import { adaptChecks, blocking } from '@/features/settings/readiness'
import type { ReadyResponse } from '@/shared/api/client'
import type { Account } from '@/shared/api/types'

function ready(overrides: Partial<ReadyResponse['checks']> = {}): ReadyResponse {
  return {
    status: 'ready',
    checks: {
      config: { ok: true, missing_env: [] },
      proxy: { enabled: false, telegram: false, exchanges: false, llm: false },
      trading: { live_enabled: false },
      database: { ok: true },
      exchanges: { ok: true, accounts: 1, unhealthy: [] },
      ...overrides,
    },
  }
}

function account(overrides: Partial<Account> = {}): Account {
  return {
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
    key_fingerprint: 'abc123',
    key_version: 1,
    has_credentials: true,
    balance_free: '99717',
    balance_total: '99717',
    balance_asset: 'VST',
    balance_at: null,
    created_at: new Date().toISOString(),
    ...overrides,
  }
}

describe('the readiness panel', () => {
  it('shows nothing at all before the probe has answered', () => {
    // "Not asked yet" and "asked, and it is fine" must not look the same here.
    expect(adaptChecks(undefined, [])).toEqual([])
  })

  it('reports a missing master key as a failure, not as a tick', () => {
    // The exact case the constants would have got wrong: without this key no
    // stored credential can be decrypted, so nothing can trade at all.
    const checks = adaptChecks(
      ready({ config: { ok: false, missing_env: ['SST_MASTER_KEY'] } }),
      [],
    )
    const key = checks.find((check) => check.key === 'masterKey')

    expect(key?.state).toBe('fail')
    // That this row is blocking, rather than a count of every blocking row.
    // The count was 1 only because an owner with no exchange account used to
    // produce no venue row at all -- which is the defect below.
    expect(key?.critical).toBe(true)
    expect(blocking(checks)).toBeGreaterThan(0)
  })

  it('puts a missing Telethon session on the Telegram row, not on a general one', () => {
    // The owner has to know *which* thing to go and fix. "Something is missing"
    // is not a readiness panel.
    const checks = adaptChecks(
      ready({ config: { ok: false, missing_env: ['TELETHON_SESSION_STRING'] } }),
      [],
    )

    expect(checks.find((c) => c.key === 'telegram')?.state).toBe('fail')
    expect(checks.find((c) => c.key === 'masterKey')?.state).toBe('ok')
  })

  it('names each venue by the account rather than by a fixed pair', () => {
    // The fixture hard-coded "BingX demo" and "BingX live". A second demo
    // account, or a renamed one, appeared nowhere.
    const checks = adaptChecks(ready(), [
      account({ account_id: 1, label: 'demo-one' }),
      account({
        account_id: 2,
        label: 'demo-two',
        health: 'unhealthy',
        health_error: 'IP not allowed',
      }),
    ])
    const venues = checks.filter((check) => check.key === 'venue')

    expect(venues.map((v) => v.name)).toEqual(['demo-one', 'demo-two'])
    expect(venues[1].state).toBe('fail')
    // The venue's own sentence. "Incorrect apiKey" and "IP not allowed" send an
    // operator to completely different places, and paraphrasing loses that.
    expect(venues[1].detail).toBe('IP not allowed')
  })

  it('does not colour a degraded venue green', () => {
    const [venue] = adaptChecks(ready(), [account({ health: 'degraded' })]).filter(
      (check) => check.key === 'venue',
    )
    expect(venue.state).toBe('warn')
  })

  it('reports a database it could not reach as unknown, not as broken', () => {
    // `null` means the probe never got to ask. That is a different fact from a
    // database that answered "no", and it sends you somewhere else.
    const checks = adaptChecks(ready({ database: { ok: null } }), [])
    expect(checks.find((check) => check.key === 'db')?.state).toBe('unknown')
  })

  it('reports live trading as a choice, never as a problem', () => {
    // It turned the panel amber -- "working, with problems, 8 of 9 healthy" --
    // on the client's box the moment the deployment allowed live trading,
    // before anyone had armed it. Off, allowed and armed are the owner's
    // decisions, and the words say which.
    const row = (value: Parameters<typeof adaptChecks>[0], armed?: boolean) =>
      adaptChecks(value, [], armed).find((check) => check.key === 'live')
    const allowed = ready({ trading: { live_enabled: true } })

    expect(row(ready())).toMatchObject({ state: 'ok', copy: 'off' })
    expect(row(allowed, false)).toMatchObject({ state: 'ok', copy: 'allowed' })
    expect(row(allowed, true)).toMatchObject({ state: 'ok', copy: 'armed' })
  })

  it('has no row for anything nothing measures', () => {
    // The fixture had a clock-skew row that was always green. Nothing in this
    // system measures clock skew, so that tick was a claim with no basis.
    const keys = adaptChecks(ready(), []).map((check) => check.key)
    expect(keys).not.toContain('clock')
  })
})

describe('an owner with no exchange account', () => {
  /**
   * The panel reported "8 of 8 healthy, everything is ready" on a system with
   * nowhere to trade, and it was on screen in front of the client.
   *
   * Venue rows are built one per account, so zero accounts drew zero rows --
   * and the headline counts what it drew. `/health/ready` says
   * `exchanges: { ok: null, detail: "no exchange account configured" }`, which
   * this adapter ignored entirely.
   */
  it('still gets a venue row, because that absence is the whole problem', () => {
    const checks = adaptChecks(ready(), [])
    const venue = checks.find((check) => check.key === 'venueMissing')

    expect(venue, 'no account must still produce a row').toBeDefined()
    expect(venue?.state).toBe('fail')
  })

  it('counts as blocking, so the panel cannot say everything is ready', () => {
    // Harder than any configuration row above it: a missing key can be typed
    // in, but with no venue there is nothing for a signal to reach at all.
    expect(blocking(adaptChecks(ready(), []))).toBeGreaterThan(0)
  })

  it('says nothing of the kind once an account exists', () => {
    const checks = adaptChecks(ready(), [
      { account_id: 1, label: 'bingx-testnet', health: 'healthy' } as never,
    ])

    expect(checks.find((check) => check.key === 'venueMissing')).toBeUndefined()
    expect(blocking(checks)).toBe(0)
  })
})

describe('the proxy', () => {
  /**
   * It used to be a row, and it reported `unknown` whenever it was switched
   * off -- which is the deliberate, correct setting on the VPS, where the venue
   * answers directly. `Readiness` lets one unknown drag the whole headline to
   * unknown and counts rows out of the total, so the only configuration the box
   * actually runs made the panel say "8 of 9" and decline to call itself
   * healthy. The client read that as a fault and asked for it to go.
   */

  it('is not a readiness row, on or off', () => {
    for (const enabled of [false, true]) {
      const checks = adaptChecks(
        ready({ proxy: { enabled, telegram: false, exchanges: false, llm: false } }),
        [account()],
      )
      expect(checks.map((check) => check.key)).not.toContain('proxy')
    }
  })

  it('leaves a healthy box with nothing unknown on it', () => {
    // The symptom, stated as the thing that must stay true: a correctly
    // configured server with the proxy off has no indeterminate row at all.
    const checks = adaptChecks(ready(), [account()])

    expect(checks.filter((check) => check.state === 'unknown')).toEqual([])
    expect(blocking(checks)).toBe(0)
    expect(checks.every((check) => check.state === 'ok')).toBe(true)
  })
})
