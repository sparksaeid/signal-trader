/**
 * A panel left open across a deploy reloads into the new bundle when the owner
 * comes back to it -- and does nothing on the dev server or when nothing changed.
 */

import { afterEach, describe, expect, it, vi } from 'vitest'

import { isStale, servedBundle, watchForNewRelease } from '@/app/version'

function running(src: string | null): Document {
  const doc = document.implementation.createHTMLDocument('app')
  if (src !== null) {
    const script = doc.createElement('script')
    script.type = 'module'
    script.src = src
    doc.head.appendChild(script)
  }
  return doc
}

function serving(html: string) {
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(html, { status: 200 }))
}

const INDEX = (bundle: string) =>
  `<!doctype html><html><head><script type="module" crossorigin src="/assets/${bundle}"></script></head></html>`

afterEach(() => vi.restoreAllMocks())

describe('the served bundle', () => {
  it('is read out of index.html as Vite writes it', () => {
    expect(servedBundle(INDEX('index-Da4Bgy_5.js'))).toBe('/assets/index-Da4Bgy_5.js')
  })

  it('is nothing when the page names no hashed bundle', () => {
    expect(servedBundle('<script type="module" src="/src/main.tsx"></script>')).toBeNull()
  })
})

describe('a stale panel', () => {
  it('is one whose bundle is not the one the server now serves', async () => {
    serving(INDEX('index-NEW.js'))
    expect(await isStale(running('/assets/index-OLD.js'))).toBe(true)
  })

  it('is not one running the served bundle', async () => {
    serving(INDEX('index-SAME.js'))
    expect(await isStale(running('/assets/index-SAME.js'))).toBe(false)
  })

  it('is never the dev server, which has no hashed bundle', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch')
    expect(await isStale(running(null))).toBe(false)
    expect(fetchSpy).not.toHaveBeenCalled()
  })
})

describe('watching', () => {
  it('asks only when the app comes back into view', async () => {
    const reload = vi.fn()
    const fetchSpy = vi.spyOn(globalThis, 'fetch')
    const stop = watchForNewRelease(reload)
    // The test document runs no hashed bundle, so a check resolves "not stale";
    // what matters here is that nothing reloads on its own.
    await Promise.resolve()
    expect(reload).not.toHaveBeenCalled()
    expect(fetchSpy).not.toHaveBeenCalled()
    stop()
  })
})
