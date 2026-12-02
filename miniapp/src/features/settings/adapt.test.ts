/**
 * Accounts and channels, into the settings rows.
 *
 * The property that matters most here is that "monitoring because you chose it"
 * and "monitoring because you have not chosen" stay distinguishable. They look
 * identical on screen otherwise, and only one of them changes when the owner
 * edits their default.
 */

import { describe, expect, it } from 'vitest'

import { adaptAccounts, adaptChannels } from '@/features/settings/adapt'
import type { Account, Channel, Route } from '@/shared/api/types'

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
    key_fingerprint: '43044e18',
    key_version: 1,
    has_credentials: true,
    balance_free: '10480.5',
    balance_total: '10480.5',
    balance_asset: 'VST',
    balance_at: null,
    created_at: new Date().toISOString(),
    ...overrides,
  }
}

function channel(overrides: Partial<Channel> = {}): Channel {
  return {
    channel_id: 2,
    tg_chat_id: -100777,
    title: 'Test Signals',
    username: null,
    kind: 'channel',
    is_private: true,
    is_enabled: true,
    allow_parallel_same_symbol: null,
    effective_allow_parallel_same_symbol: false,
    language: 'fa',
    mode: null,
    effective_mode: 'monitoring',
    risk_profile_id: null,
    monitoring_account_id: 1,
    trading_account_id: null,
    messages_seen: 42,
    signals_parsed: 18,
    created_at: new Date().toISOString(),
    ...overrides,
  }
}

describe('accounts', () => {
  it('shows the fingerprint, which is all there is to show', () => {
    // No endpoint returns a credential, not even a masked tail, so there is
    // nothing here to mask. The fingerprint is a hash the system already keeps.
    const [row] = adaptAccounts([account()])
    expect(row.fingerprint).toBe('43044e18')
    expect(row.version).toBe(1)
  })

  it('leaves the fingerprint empty when no key is stored', () => {
    // Rather than dashes, which would look like a key.
    const [row] = adaptAccounts([account({ key_fingerprint: null, has_credentials: false })])
    expect(row.fingerprint).toBe('')
  })

  it.each([
    ['healthy', 'long'],
    ['unhealthy', 'short'],
    ['degraded', 'neutral'],
    ['unknown', 'neutral'],
  ])('reads %s as %s', (health, tone) => {
    // Three tones for four states, and that is right: degraded and unknown are
    // neither good nor bad, which is exactly what they mean.
    expect(adaptAccounts([account({ health })])[0].health).toBe(tone)
  })

  it('names the venue and the environment separately', () => {
    const [row] = adaptAccounts([account()])
    expect(row.venue).toBe('BingX')
    expect(row.env).toBe('demo')
  })

  it('calls the paper simulator by its own name', () => {
    const [row] = adaptAccounts([account({ exchange: 'paper', environment: 'paper' })])
    expect(row.venue).toBe('paper')
    expect(row.env).toBe('paper')
  })

  it('always reports native stops', () => {
    // Nothing in this system simulates one. A venue that could not hold a stop
    // would not be configurable here at all -- see ADR-011.
    expect(adaptAccounts([account()])[0].nativeStops).toBe(true)
  })
})

describe('channels', () => {
  it('shows the resolved mode and marks it inherited', () => {
    const [row] = adaptChannels([channel()], [], [account()])
    expect(row.mode).toBe('monitoring')
    expect(row.source).toBe('inherited')
  })

  it('marks a mode the channel chose as its own', () => {
    const [row] = adaptChannels(
      [channel({ mode: 'trading', effective_mode: 'trading' })],
      [],
      [account()],
    )
    expect(row.mode).toBe('trading')
    expect(row.source).toBe('direct')
  })

  it('distinguishes the two even when they resolve the same way', () => {
    // The whole point. Both read "monitoring" on screen; only one of them
    // changes when the owner edits their default.
    const inherited = adaptChannels([channel({ mode: null })], [], [account()])[0]
    const chosen = adaptChannels([channel({ mode: 'monitoring' })], [], [account()])[0]
    expect(inherited.mode).toBe(chosen.mode)
    expect(inherited.source).not.toBe(chosen.source)
  })

  it('names the account an explicit route sends it to', () => {
    const route: Route = {
      route_id: 1,
      channel_id: 2,
      account_id: 1,
      account_label: 'bingx-live',
      is_enabled: true,
      risk_profile_id: null,
      size_multiplier: '1',
      invert_side: false,
    }
    expect(adaptChannels([channel()], [route], [account()])[0].account).toBe('bingx-live')
  })

  it('ignores a route that is switched off', () => {
    // A disabled row is a decision not to send there, and reading it as the
    // destination would show the owner a route that does not run.
    const route: Route = {
      route_id: 1,
      channel_id: 2,
      account_id: 1,
      account_label: 'bingx-live',
      is_enabled: false,
      risk_profile_id: null,
      size_multiplier: '1',
      invert_side: false,
    }
    expect(adaptChannels([channel()], [route], [account()])[0].account).toBe('bingx-testnet')
  })

  it('falls back to the channel own account when nothing is routed', () => {
    expect(adaptChannels([channel()], [], [account()])[0].account).toBe('bingx-testnet')
  })

  it('carries the parsed count, which is what the row reports', () => {
    expect(adaptChannels([channel()], [], [])[0].signals).toBe(18)
  })

  it('is empty rather than throwing before anything loads', () => {
    expect(adaptChannels(undefined, undefined, undefined)).toEqual([])
    expect(adaptAccounts(undefined)).toEqual([])
  })
})
