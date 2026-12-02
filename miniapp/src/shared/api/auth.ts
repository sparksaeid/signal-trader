/**
 * The session, and the one thing it must never do: ask the owner to log in.
 *
 * Telegram already authenticated them. `WebApp.initData` is a signed statement
 * of who is using the app, and the server verifies its HMAC against the bot
 * token -- so signing in is a round trip the owner never sees, and an expired
 * token is a round trip they never see either.
 *
 * **The token lives in memory, not in `localStorage`.** It is short-lived and
 * `initData` can mint another at any moment, so persisting it buys nothing and
 * costs a credential sitting in storage that any script on the page can read.
 * A cold open pays one extra request; that is the correct trade.
 *
 * **The session slides forward while it is still valid.** `initData` is signed
 * once, when the panel opens, and never again while it stays open -- so it
 * cannot be what keeps a long session alive. Re-signing in with it at minute
 * fifteen used to be refused as stale, and the app answered every request with
 * "that did not load" until it was closed and reopened. Now a timer asks
 * `/auth/refresh` a few minutes before expiry, using the token itself, and
 * `initData` is only the fallback for a phone that slept through the deadline.
 *
 * **One refresh at a time.** A screen that fans out into four requests and hits
 * a expired token would otherwise mint four tokens and race. The in-flight
 * promise is shared, so the fourth caller waits on the first caller's exchange.
 */

import { initData } from '@/shared/telegram'

interface TokenResponse {
  token: string
  expires_at: string
}

/** Refresh this long before the token runs out. */
const EARLY_MS = 3 * 60_000
/** Treat a token this close to expiry as already gone. */
const MARGIN_MS = 30_000

let token: string | null = null
let expiresAt = 0
let refreshing: Promise<string> | null = null
let timer: ReturnType<typeof setTimeout> | null = null

function cancelTimer(): void {
  if (timer !== null) clearTimeout(timer)
  timer = null
}

function adopt(body: TokenResponse): string {
  token = body.token
  expiresAt = Date.parse(body.expires_at) || 0
  cancelTimer()
  if (expiresAt) {
    const delay = Math.max(expiresAt - Date.now() - EARLY_MS, 5_000)
    // A timer is a promise, not a guarantee: a backgrounded webview stops
    // running them. `ensureToken` checks the clock itself for exactly that case.
    timer = setTimeout(() => {
      void renew().catch(() => undefined)
    }, delay)
  }
  return body.token
}

function fresh(): boolean {
  return token !== null && Date.now() < expiresAt - MARGIN_MS
}

/** Forget the session. The next request re-authenticates from `initData`. */
export function clearToken(): void {
  token = null
  expiresAt = 0
  refreshing = null
  cancelTimer()
}

export function currentToken(): string | null {
  return token
}

/**
 * Exchange `initData` for a bearer token.
 *
 * Throws when Telegram gave us nothing to exchange -- which in practice means
 * the app is open in a plain browser rather than in Telegram. That is a real
 * state during development and the caller renders it, rather than retrying
 * forever against a door that will not open.
 */
async function exchange(): Promise<string> {
  const payload = initData()
  if (!payload) {
    throw new Error(
      'no Telegram initData: open this inside Telegram, or run the API with a dev owner',
    )
  }

  const response = await fetch('/api/v1/auth/telegram', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ init_data: payload }),
  })
  if (!response.ok) {
    const body = await response.text()
    throw new Error(`sign-in refused (${response.status}): ${body}`)
  }
  return adopt((await response.json()) as TokenResponse)
}

/** Trade a still-valid token for a new one. */
async function slide(current: string): Promise<string> {
  const response = await fetch('/api/v1/auth/refresh', {
    method: 'POST',
    headers: { Accept: 'application/json', Authorization: `Bearer ${current}` },
  })
  if (!response.ok) throw new Error(`refresh refused (${response.status})`)
  return adopt((await response.json()) as TokenResponse)
}

/**
 * A new token by whichever door is still open: the current token if it has not
 * expired, `initData` otherwise -- or if the slide is refused.
 */
function renew(): Promise<string> {
  if (!refreshing) {
    const current = token !== null && Date.now() < expiresAt ? token : null
    const attempt = current ? slide(current).catch(() => exchange()) : exchange()
    refreshing = attempt.finally(() => {
      refreshing = null
    })
  }
  return refreshing
}

/**
 * The current token, minting one if there is none or it has run out.
 *
 * Callers share a single in-flight exchange: four requests firing at once on a
 * cold open produce one sign-in, not four.
 */
export async function ensureToken(): Promise<string> {
  if (fresh() && token) return token
  return renew()
}

/**
 * Drop the current token and mint a fresh one. Used after the server refused
 * the token, so the token itself is not worth offering again.
 */
export async function refreshToken(): Promise<string> {
  token = null
  expiresAt = 0
  cancelTimer()
  return renew()
}
