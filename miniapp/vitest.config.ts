/**
 * Test configuration.
 *
 * `jsdom` rather than a browser, because everything these tests assert is
 * structural: which element sits inside which, what direction a row is in, what
 * a geometry function computes. The things a browser is needed for -- that a
 * blur renders, that a spring settles -- are checked by looking, and pretending
 * jsdom can check them would be worse than not checking.
 *
 * **What lives here is the class of defect the client kept finding by hand.**
 * Five this week, none caught by any suite: three direction bugs, a filter that
 * removed itself, and a destructive control hidden under a card. Every one of
 * them is a DOM assertion, and every one of them would have failed from the
 * commit that introduced it.
 */

import react from '@vitejs/plugin-react'
import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vitest/config'

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) },
  },
  test: {
    // `threads`, not the default `forks`. The project path contains spaces, and
    // the forks pool spawns a child process whose URL is percent-encoded on
    // Windows -- the worker never answers and every file times out at sixty
    // seconds with no test having run. Worker threads share the process and do
    // not care about the path.
    pool: 'threads',
    // One file at a time. The same percent-encoded path defeats *concurrent*
    // thread startup as well: spin up three workers at once and they all time
    // out waiting to be addressed, which reads as "no tests" rather than as a
    // failure. Serially they start fine. Three test files cost a minute; a
    // suite that silently runs nothing costs more than that.
    fileParallelism: false,
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./src/test/setup.ts'],
    css: false,
    include: ['src/**/*.test.{ts,tsx}'],
  },
})
