/**
 * When the app last heard from the server, and whether it still is.
 *
 * One store rather than a prop threaded through five screens, because the two
 * things that need it sit at opposite ends of the tree: the header renders the
 * answer, and the data layer produces it.
 *
 * **Staleness is the failure a live dashboard hides.** If the connection drops,
 * the numbers stop moving -- and a market that went quiet looks exactly the
 * same. Without something that says "last heard from at", the app fails toward
 * looking fine, which is the worst direction for a screen about money.
 *
 * In 7.5 the websocket calls `touch()` on every frame it accepts and
 * `setConnection()` on open, close and retry. Until then the dashboard's own
 * ticker touches it, so the plumbing is exercised rather than theoretical.
 */

import { create } from 'zustand'

export type Connection = 'live' | 'connecting' | 'offline'

interface LiveState {
  connection: Connection
  /** Epoch milliseconds of the last accepted update. */
  lastUpdate: number
  /** True once the active screen has moved off its top. Read by the header,
      which should be a hairline over content and nothing at all over the top of
      a page -- a border that is always there is a border doing no work. */
  scrolled: boolean
  touch: () => void
  setConnection: (connection: Connection) => void
  setScrolled: (scrolled: boolean) => void
}

export const useLive = create<LiveState>((set, get) => ({
  connection: 'live',
  lastUpdate: Date.now(),
  scrolled: false,
  touch: () => set({ lastUpdate: Date.now() }),
  setConnection: (connection) => set({ connection }),
  // Guarded, because a scroll event fires at the refresh rate and this is a
  // boolean that changes twice a page.
  setScrolled: (scrolled) => {
    if (get().scrolled !== scrolled) set({ scrolled })
  },
}))
