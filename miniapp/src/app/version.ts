/**
 * Come back to a new release rather than running the old one for days.
 *
 * **A deploy does not reach a panel that is already open.** The bundle is in
 * memory, and the webview keeps it until it is destroyed. On 2026-09-13 a panel
 * opened before the session-refresh fix went on reconnecting its socket with a
 * dead token, about two hundred times an hour, for a whole night -- showing no
 * live price and a dashboard that never changed, which is exactly what the
 * owner then reported as "prices do not update".
 *
 * So when the app comes back into view it asks the server which bundle
 * `index.html` now names, and reloads if that is not the one running. Only on a
 * return to the app, never on a timer: a reload while somebody is halfway
 * through editing a risk profile would throw their input away, and coming back
 * from another app is the moment nothing is in progress.
 */

/** The bundle this page is running, as a path, or `null` on the dev server. */
export function runningBundle(doc: Document = document): string | null {
  const script = doc.querySelector<HTMLScriptElement>('script[type="module"][src*="/assets/"]')
  return script ? new URL(script.src, window.location.href).pathname : null
}

/** The bundle a fresh `index.html` names, or `null` if it names none. */
export function servedBundle(html: string): string | null {
  const match = /<script\b[^>]*\btype="module"[^>]*\bsrc="([^"]*\/assets\/[^"]+)"/.exec(html)
  return match ? new URL(match[1], window.location.href).pathname : null
}

export async function isStale(doc: Document = document): Promise<boolean> {
  const running = runningBundle(doc)
  if (running === null) return false
  const response = await fetch('/', { cache: 'no-store', credentials: 'same-origin' })
  if (!response.ok) return false
  const served = servedBundle(await response.text())
  return served !== null && served !== running
}

/** Start watching. Returns the function that stops it. */
export function watchForNewRelease(reload: () => void = () => window.location.reload()) {
  const onVisible = () => {
    if (document.visibilityState !== 'visible') return
    isStale()
      .then((stale) => {
        if (stale) reload()
      })
      // Offline, or the server mid-restart: the next return asks again.
      .catch(() => undefined)
  }
  document.addEventListener('visibilitychange', onVisible)
  return () => document.removeEventListener('visibilitychange', onVisible)
}
