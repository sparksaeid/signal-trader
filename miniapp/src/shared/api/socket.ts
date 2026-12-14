/**
 * The live connection, and the reconnect that keeps the screen honest.
 *
 * **A dropped connection is the failure a live dashboard hides.** The numbers
 * stop moving, and a quiet market looks exactly the same. So every state change
 * reaches `useLive`, and the header renders it -- the app has to fail toward
 * *looking* broken, which is the opposite of what a silent socket does.
 *
 * **The token goes in the first frame, never the URL.** A browser cannot set
 * headers on a WebSocket handshake, and a query string is written to every
 * access log and proxy log on the way. So the socket opens, sends
 * `{token, since_seq}`, and waits.
 *
 * **`since_seq` is what makes a reconnect cheap.** The server replays what was
 * missed; if the gap is older than its buffer it says `gap: true` and this
 * refetches through REST instead. A stale screen and a full refetch are both
 * wrong, and the sequence number is what buys the third answer.
 *
 * **Backoff is exponential with jitter.** A phone coming out of a tunnel
 * reconnects on the first try; a server that is genuinely down is not helped by
 * three hundred attempts a minute, and the jitter stops every client in the
 * world retrying on the same second.
 *
 * **Price frames are the one kind that does not invalidate.** Everything else
 * here says "something changed, go and ask" -- but a price says "here is the
 * number", four times a second, and asking the server about it would turn a
 * live feed into a refetch storm. They go to their own store instead.
 */

import type { QueryClient } from '@tanstack/react-query'

import { useLive } from '@/app/live'
import { usePrices } from '@/app/prices'
import { ensureToken, refreshToken } from '@/shared/api/auth'
import { keys } from '@/shared/api/queries'

const FIRST_RETRY_MS = 500
const MAX_RETRY_MS = 30_000

interface Frame {
  type: string
  seq?: number
  at?: string
  gap?: boolean
  replayed?: number
  data?: Record<string, unknown>
}

export class LiveSocket {
  private socket: WebSocket | null = null
  private retry = FIRST_RETRY_MS
  private timer: number | null = null
  private closed = false
  /** The last sequence number accepted. Survives a reconnect, not a reload. */
  private seq = 0
  /** A token fetch is in flight; a second `connect()` must not start another. */
  private connecting = false
  /** The server closed with 1008: the next attempt needs a new token, not this one. */
  private rejected = false

  constructor(private readonly client: QueryClient) {}

  start(): void {
    this.closed = false
    document.addEventListener('visibilitychange', this.onVisible)
    void this.connect()
  }

  stop(): void {
    this.closed = true
    document.removeEventListener('visibilitychange', this.onVisible)
    if (this.timer !== null) window.clearTimeout(this.timer)
    this.socket?.close()
    this.socket = null
  }

  /**
   * Come back immediately when the app does, rather than on the backoff.
   *
   * A phone that backgrounds Telegram suspends this socket, and the close that
   * follows starts the exponential retry. By the time the owner opens the panel
   * again the delay can be the full thirty seconds -- so the screen they are
   * looking at says "offline" and then sits there, and the first thing they do
   * is close the app and open it again, which is the behaviour every other fix
   * in this file exists to remove.
   *
   * The backoff is reset as well as retried: this is a *resume*, not the fifth
   * failed attempt against a server that is down, and treating it as the latter
   * is what made the wait long in the first place.
   */
  private onVisible = (): void => {
    if (this.closed || document.visibilityState !== 'visible') return
    if (this.socket && this.socket.readyState <= WebSocket.OPEN) return
    if (this.timer !== null) window.clearTimeout(this.timer)
    this.retry = FIRST_RETRY_MS
    void this.connect()
  }

  private url(): string {
    const scheme = window.location.protocol === 'https:' ? 'wss' : 'ws'
    return `${scheme}://${window.location.host}/api/v1/ws`
  }

  private async connect(): Promise<void> {
    if (this.closed) return
    useLive.getState().setConnection('connecting')

    // In-flight guard. A visibilitychange that lands while the token is being
    // fetched would otherwise open a second socket and a second retry chain.
    if (this.connecting) return
    this.connecting = true

    let token: string
    try {
      // After the server refused the token, offering it again is what kept
      // this socket closing with 1008 every few seconds for ever: `ensureToken`
      // trusts the client's clock, and the client thought the token was fine.
      token = this.rejected ? await refreshToken() : await ensureToken()
      this.rejected = false
    } catch {
      // No initData, or the door is shut. Retrying is right -- the app may be
      // opening before Telegram has injected the bridge.
      this.connecting = false
      this.scheduleRetry()
      return
    }
    this.connecting = false
    if (this.closed) return

    const socket = new WebSocket(this.url())
    this.socket = socket

    socket.onopen = () => {
      socket.send(JSON.stringify({ token, since_seq: this.seq }))
    }

    socket.onmessage = (event) => {
      let frame: Frame
      try {
        frame = JSON.parse(event.data as string) as Frame
      } catch {
        // A frame we cannot parse is dropped rather than rendered. Nothing
        // downstream should ever see a half-understood event.
        return
      }
      this.handle(frame)
    }

    socket.onclose = (event) => {
      this.socket = null
      // 1008 is the server refusing the token (routers/ws.py). The next attempt
      // must mint a new one rather than present the refused one again.
      if (event.code === 1008) this.rejected = true
      if (this.closed) return
      useLive.getState().setConnection('offline')
      this.scheduleRetry()
    }

    socket.onerror = () => {
      // `onclose` always follows, and that is where the retry lives. Handling
      // both would schedule two.
      socket.close()
    }
  }

  private handle(frame: Frame): void {
    const live = useLive.getState()

    if (frame.type === 'hello') {
      live.setConnection('live')
      this.retry = FIRST_RETRY_MS
      // `this.seq > 0` is what makes this a *reconnect* rather than a launch.
      //
      // `seq` does not survive a reload and Telegram destroys the webview when
      // the panel closes, so every cold open said `since_seq: 0` -- and the
      // server calls that a gap the moment its ring buffer has wrapped, which
      // on a live process is always: price frames go through the same hub four
      // times a second per open symbol, so the 200-event buffer laps about a
      // minute after the first position opens.
      //
      // So this fired on *every* launch, and it fired while the opening queries
      // were still in flight -- `refetchQueries` cancels and reissues, so the
      // whole first-paint request set was paid for twice. At seq 0 there is
      // nothing stale to refresh: the cache is empty and those queries are
      // already fetching.
      if (frame.gap && this.seq > 0) this.refetchServerState()
      if (typeof frame.seq === 'number') this.seq = frame.seq
      return
    }

    if (frame.type === 'ping') {
      // Proof of life. Touching the clock is the whole point: without it a
      // quiet market and a dead socket look identical.
      live.touch()
      return
    }

    if (frame.type === 'gap') {
      this.refetchServerState()
      return
    }

    if (typeof frame.seq === 'number') this.seq = frame.seq
    live.touch()
    live.setConnection('live')

    // Prices go straight to their own store and stop there. They arrive up to
    // four times a second, and routing them through invalidation would mean
    // four `/trades` requests a second per symbol -- a refetch storm dressed up
    // as a live feed.
    if (frame.type === 'price.update') {
      const data = frame.data ?? {}
      if (typeof data.symbol === 'string' && typeof data.mark === 'string') {
        usePrices.getState().record({
          symbol: data.symbol,
          tradeId: typeof data.trade_id === 'number' ? data.trade_id : null,
          mark: data.mark,
          source: data.price_source === 'last' ? 'last' : 'mark',
          last: typeof data.last === 'string' ? data.last : null,
          venueMark: typeof data.venue_mark === 'string' ? data.venue_mark : null,
          unrealizedPnl: typeof data.unrealized_pnl === 'string' ? data.unrealized_pnl : null,
        })
      }
      return
    }

    this.invalidateFor(frame.type)
  }

  /**
   * Ask again for whatever this event changed.
   *
   * Invalidation rather than patching the cache from the payload, and the
   * reason is the same one the mutations give: the venue is the authority on
   * every number here, and a client that wrote its own version would drift from
   * it silently. The event says *that* something changed; the server says what.
   */
  /**
   * Ask again for everything the *event stream* is the authority on.
   *
   * Named, not a bare `invalidateQueries()`. The bare form matches every query
   * in the cache and refetches every mounted one -- the enum catalogue, the
   * venue list, the risk templates, and `/dialogs`, which is an MTProto round
   * trip to Telegram. None of those are affected by a hole in the event stream;
   * they change when the owner changes them, and the mutations already say so.
   */
  private refetchServerState(): void {
    for (const key of [
      keys.system,
      keys.signals,
      keys.channels,
      keys.accounts,
      keys.ready,
      ['trades'],
      ['reports'],
    ]) {
      void this.client.invalidateQueries({ queryKey: key })
    }
  }

  /**
   * Ask the server again for everything this event could have changed.
   *
   * **Wider than it was, on purpose.** The old map had three outcomes and each
   * one `return`ed early, so `system.state` never refreshed `/trades`, an
   * account going unhealthy refreshed nothing at all, and a closed position
   * never touched the reports. The rule now is: name every query the event can
   * move, and stop guessing that one screen is the only one affected.
   *
   * Over-invalidating is cheap here -- an invalidated query only refetches if
   * something is mounted and watching it -- and under-invalidating is the
   * defect the owner reported as "I have to close the app and open it again".
   */
  private invalidateFor(type: string): void {
    const kind = type.startsWith('notification.') ? type.slice('notification.'.length) : type
    const refresh = (...sets: readonly (readonly unknown[])[]) => {
      for (const queryKey of sets) void this.client.invalidateQueries({ queryKey })
    }

    if (kind.startsWith('signal')) {
      // The channel rows carry "messages seen" and "signals parsed", and a
      // parse moves both. The system state carries today's counters.
      refresh(keys.signals, keys.channels, keys.system)
      return
    }
    if (kind === 'system.state' || kind === 'kill_switch') {
      // Not only the system row. Arming, the kill switch and a soft pause all
      // change whether the next signal can trade, which the readiness panel
      // and the "if a signal arrived now" explainer both draw -- and a kill
      // switch cancels resting orders, which is a trade change.
      refresh(keys.system, keys.ready, ['trades'])
      return
    }
    if (kind === 'account_unhealthy') {
      // The one event that moves the accounts list. Without it a revoked key
      // flips the account to unhealthy, every signal is silently refused, and
      // the settings screen goes on showing a green tick until the Mini App is
      // closed and reopened.
      refresh(keys.accounts, keys.ready, keys.system)
      return
    }
    if (kind === 'position_closed' || kind === 'daily_summary') {
      // A closed trade is the only thing that moves a report, and `useReport`
      // says in its own docstring that the socket tells it -- which was true of
      // nothing until now.
      refresh(['trades'], ['reports'], keys.system, keys.signals)
      return
    }
    // Everything else is about a position: opened, a target filled, a stop
    // moved, an order refused, protection lost.
    //
    // The signals too. Each signal card carries its trade's outcome, and the
    // list is fetched on `signal.parsed` -- a second before the executor has
    // made the trade. Nothing refreshed it after, so a signal that opened a
    // position sat on the dashboard as "refused", grey, with no channel, until
    // the app was reopened. Found on the client's demo account, 2026-09-14.
    refresh(['trades'], keys.system, keys.signals)
  }

  private scheduleRetry(): void {
    if (this.closed) return
    // Full jitter: the delay is anywhere in [0, retry), which spreads a fleet
    // of reconnecting clients instead of synchronising them.
    const delay = Math.random() * this.retry
    this.retry = Math.min(this.retry * 2, MAX_RETRY_MS)
    this.timer = window.setTimeout(() => {
      void this.connect()
    }, delay)
  }
}

/** Re-authenticate and reconnect. For a token that has genuinely gone stale. */
export async function reconnect(socket: LiveSocket): Promise<void> {
  await refreshToken()
  socket.stop()
  socket.start()
}
