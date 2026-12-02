/**
 * API client.
 *
 * Same-origin by construction: FastAPI serves this bundle, so there is no base
 * URL to configure and no CORS to get wrong.
 *
 * **The error envelope is preserved, not flattened.** The server sends
 * `{code, message, detail, correlation_id}` where `message` is *already*
 * localised -- the vocabulary lives in Python and copying it into TypeScript is
 * how the two come to disagree. So `ApiError` carries all four and screens
 * render `message`; nothing here writes a sentence of its own.
 *
 * **A 401 is retried exactly once, silently.** The token is fifteen minutes
 * long and `initData` can mint another at any time, so an expired session is a
 * round trip the owner never sees. Once, though: a second 401 after a fresh
 * token means something is actually wrong -- the wrong owner, a changed bot
 * token -- and retrying that in a loop would hammer the door instead of showing
 * the problem.
 */

import { ensureToken, refreshToken } from '@/shared/api/auth'
import i18n from '@/shared/i18n'

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    readonly body?: unknown,
  ) {
    super(message)
    this.name = 'ApiError'
  }

  /** The stable machine name. Switch on this, never on `message`. */
  get code(): string | undefined {
    return isEnvelope(this.body) ? this.body.code : undefined
  }

  /** Already in the owner's language. Render it; do not translate it. */
  get localised(): string | undefined {
    return isEnvelope(this.body) ? this.body.message : undefined
  }

  /** The numbers behind the refusal: the limit that was hit, the field. */
  get detail(): Record<string, unknown> | undefined {
    return isEnvelope(this.body) ? this.body.detail : undefined
  }

  /** On every error including the 500s. Half of a complete bug report. */
  get correlationId(): string | undefined {
    return isEnvelope(this.body) ? this.body.correlation_id : undefined
  }
}

interface Envelope {
  code: string
  message: string
  detail?: Record<string, unknown>
  correlation_id?: string
}

function isEnvelope(body: unknown): body is Envelope {
  return typeof body === 'object' && body !== null && 'code' in body && 'message' in body
}

function parse(text: string): unknown {
  if (!text) return undefined
  try {
    return JSON.parse(text)
  } catch {
    return text
  }
}

async function send(path: string, init: RequestInit, token: string): Promise<Response> {
  return fetch(path.startsWith('/') ? path : `/api/v1/${path}`, {
    ...init,
    headers: {
      Accept: 'application/json',
      // The app's language, not the device's. Endpoints that never read the
      // owner row answer in `Accept-Language`, and a phone set to English sent
      // "en" -- so a Persian screen toasted "This conflicts with the current
      // state" on the one refusal the owner most needed to read.
      'Accept-Language': i18n.language === 'en' ? 'en' : 'fa',
      Authorization: `Bearer ${token}`,
      ...(init.headers ?? {}),
    },
  })
}

/** An authenticated request. Signs in first if there is no session yet. */
export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response = await send(path, init, await ensureToken())

  if (response.status === 401) {
    response = await send(path, init, await refreshToken())
  }

  const body = parse(await response.text())

  // Every refusal throws, 503 included.
  //
  // This used to exempt 503 with the comment "503 from /health/ready is a real
  // answer" -- which is true, and which `open()` below is what serves. The
  // exemption here protected nothing and cost something: any *other* endpoint
  // answering 503 returned its error envelope typed as the success shape, so
  // the caller got `{code, message}` where it expected its data and failed
  // somewhere else entirely. `/dialogs` answering "Telegram is not connected"
  // reached a component as `dialogs.map is not a function`.
  if (!response.ok) {
    const message = isEnvelope(body) ? body.message : `${response.status} ${response.statusText}`
    throw new ApiError(response.status, message, body)
  }
  return body as T
}

/** A request that needs no session. Only the health probes qualify.
 *
 * 503 is a real answer *here*: `/health/ready` reports "not ready" that way and
 * the body carries the list of what is missing, which is the whole point of
 * asking. That exemption belongs to this function and not to `api()`.
 */
export async function open<T>(path: string): Promise<T> {
  const response = await fetch(path, { headers: { Accept: 'application/json' } })
  const body = parse(await response.text())
  if (!response.ok && response.status !== 503) {
    throw new ApiError(response.status, `${response.status} ${response.statusText}`, body)
  }
  return body as T
}

export interface HealthResponse {
  status: string
  version: string
  env: string
  uptime_seconds: number
}

export interface ReadyResponse {
  status: 'ready' | 'not_ready'
  checks: {
    config: { ok: boolean; missing_env: string[] }
    proxy: { enabled: boolean; telegram: boolean; exchanges: boolean; llm: boolean }
    trading: { live_enabled: boolean }
    database: { ok: boolean | null; detail?: string }
    exchanges: { ok: boolean | null; detail?: string; accounts?: number; unhealthy?: string[] }
    /**
     * Whether anything is configured that could read a message.
     *
     * No LLM key is in the server's `missing_for_full_boot`, so a box deployed
     * without one boots clean, reports ready, and refuses every message with
     * `no_model` -- labelled "Pattern" on the signals tab, because the model
     * never ran. Nothing said so until this row existed.
     */
    models?: { ok: boolean; owner_models: number | null; configured_fallback: boolean }
  }
}

export const getHealth = () => open<HealthResponse>('/api/v1/health')
export const getReady = () => open<ReadyResponse>('/api/v1/health/ready')
