/**
 * Accounts and channels, from the server into what the settings rows render.
 *
 * **A fingerprint is shown; a key never is.** The server has no endpoint that
 * returns a credential, not even a masked tail, so there is nothing here to
 * mask -- `key_fingerprint` is a hash the system already keeps to tell two
 * accounts apart, and `key_version` is a counter that says a rotation actually
 * happened.
 *
 * **A channel's mode is the resolved one, and where it came from is its own
 * field.** `mode` on the row is nullable and means "inherit"; the server sends
 * both what the row says and what that currently resolves to. The screen shows
 * the resolved answer and marks it `inherited`, because "monitoring, because
 * you have not chosen" and "monitoring, because you chose it" are different
 * facts and the owner is entitled to both.
 */

import type { Account, Channel, OwnerDefaults, Route } from '@/shared/api/types'

export interface AdaptedAccount {
  id: number
  label: string
  venue: 'BingX' | 'mt5' | 'paper'
  env: 'live' | 'demo' | 'paper'
  health: 'long' | 'neutral' | 'short'
  balance: number
  fingerprint: string
  version: number
  leverage: number
  margin: 'isolated' | 'cross'
  position: 'hedge' | 'oneway'
  nativeStops: boolean
  //: Whether the venue link is up. For BingX this is the account's health as
  //: last probed; for MT5 it is the bridge heartbeat. A card that said
  //: "WebSocket connected" for a hosted terminal was stating a thing that does
  //: not exist.
  online: boolean
}

export interface AdaptedChannel {
  id: number
  title: string
  mode: 'trading' | 'monitoring'
  source: 'direct' | 'inherited'
  account: string
  enabled: boolean
  signals: number
}

const ENVIRONMENTS: Record<string, AdaptedAccount['env']> = {
  live: 'live',
  testnet: 'demo',
  paper: 'paper',
}

function num(value: string | null | undefined, fallback = 0): number {
  if (value === null || value === undefined || value === '') return fallback
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : fallback
}

export function adaptAccounts(accounts: Account[] | undefined): AdaptedAccount[] {
  if (!accounts) return []
  return accounts.map((account) => ({
    id: account.account_id,
    venue: account.exchange === 'paper' ? 'paper' : account.exchange === 'mt5' ? 'mt5' : 'BingX',
    label: account.label,
    env: ENVIRONMENTS[account.environment] ?? 'paper',
    // Three tones for four states: healthy is good, unhealthy is bad, and
    // degraded or unknown are neither -- which is exactly what they mean.
    health:
      account.health === 'healthy' ? 'long' : account.health === 'unhealthy' ? 'short' : 'neutral',
    balance: num(account.balance_total),
    // Empty rather than a placeholder when there is no credential: the row
    // renders "no key stored", and inventing dashes would look like one.
    fingerprint: account.key_fingerprint ?? '',
    version: account.key_version,
    leverage: account.default_leverage,
    margin: account.margin_mode === 'cross' ? 'cross' : 'isolated',
    position: account.position_mode === 'hedge' ? 'hedge' : 'oneway',
    // Nothing in this system simulates a stop -- every protective order is one
    // the venue holds, which is the point ADR-011 exists to make. A venue that
    // could not hold one would not be configurable here at all.
    nativeStops: true,
    online: account.health === 'healthy',
  }))
}

export function adaptChannels(
  channels: Channel[] | undefined,
  routes: Route[] | undefined,
  accounts: Account[] | undefined,
  defaults?: Pick<OwnerDefaults, 'monitoring_account_id' | 'trading_account_id'> | undefined,
): AdaptedChannel[] {
  if (!channels) return []
  const labels = new Map(accounts?.map((a) => [a.account_id, a.label]) ?? [])
  const routed = new Map<number, string>()
  for (const route of routes ?? []) {
    if (route.is_enabled && !routed.has(route.channel_id)) {
      routed.set(route.channel_id, route.account_label)
    }
  }

  return channels.map((channel) => {
    // The channel's own account, or the owner's default for that mode. The
    // chain sheet drew an empty chip for every channel that follows the
    // defaults -- which is every channel until somebody overrides one -- so it
    // said "this route goes to (nothing)" while the defaults named an account.
    const own =
      channel.effective_mode === 'trading'
        ? (channel.trading_account_id ?? defaults?.trading_account_id ?? null)
        : (channel.monitoring_account_id ?? defaults?.monitoring_account_id ?? null)
    return {
      id: channel.channel_id,
      title: channel.title,
      mode: channel.effective_mode === 'trading' ? 'trading' : 'monitoring',
      // Whether *this row* decided, or whether it is following the default.
      // The two look identical on screen otherwise, and only one of them
      // changes when the owner edits their default.
      source: channel.mode === null ? 'inherited' : 'direct',
      account: routed.get(channel.channel_id) ?? (own !== null ? (labels.get(own) ?? '') : ''),
      enabled: channel.is_enabled,
      signals: channel.signals_parsed,
    }
  })
}
