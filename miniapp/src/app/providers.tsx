import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { type ReactNode, useEffect } from 'react'

import { watchForNewRelease } from '@/app/version'
import { LiveSocket } from '@/shared/api/socket'

/**
 * Defaults tuned for a Mini App on a phone: retry once (a flaky mobile network
 * deserves one more chance, not five), and never refetch on window focus, which
 * fires constantly as the Telegram webview gains and loses focus.
 *
 * Per-resource stale times live in `shared/api/queries.ts`. A single global one
 * would be wrong for something: the dashboard goes stale in seconds and the
 * enum catalogue cannot change without a deploy.
 */
const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: 1,
      staleTime: 10_000,
      refetchOnWindowFocus: false,
    },
  },
})

export function Providers({ children }: { children: ReactNode }) {
  useEffect(() => {
    // One socket for the life of the app. Opened here rather than in a screen
    // because all five share it -- and because a socket that opened and closed
    // with a tab would reconnect every time the owner changed screens, which is
    // the one thing this app's navigation is built never to do.
    const socket = new LiveSocket(queryClient)
    socket.start()
    const stopWatching = watchForNewRelease()
    return () => {
      socket.stop()
      stopWatching()
    }
  }, [])

  return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
}
