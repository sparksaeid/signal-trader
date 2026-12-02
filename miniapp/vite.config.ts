import crypto from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath, URL } from 'node:url'

import { defineConfig, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

const root = fileURLToPath(new URL('.', import.meta.url))

/**
 * Read one value out of an env file at the repository root, Node-side.
 *
 * Deliberately not `loadEnv`: these are the *server's* settings, they are not
 * prefixed `VITE_`, and nothing here may reach the bundle. The token is used to
 * sign a payload inside this process and never leaves it.
 */
function fromDotEnv(key: string, file: string): string | undefined {
  const target = path.resolve(root, '..', file)
  if (!fs.existsSync(target)) return undefined
  for (const line of fs.readFileSync(target, 'utf8').split(/\r?\n/)) {
    const match = /^([A-Z0-9_]+)\s*=\s*(.*)$/.exec(line.trim())
    if (match && match[1] === key) return match[2].trim().replace(/^["']|["']$/g, '')
  }
  return undefined
}

/**
 * Let a plain browser open the Mini App during development.
 *
 * **Why this is needed at all.** Authentication here is `initData`: a query
 * string Telegram signs with a key derived from the bot token, verified by
 * `src/security/initdata.py`. A browser tab has none, so the app correctly shows
 * its "open this inside Telegram" screen and no UI can be worked on.
 *
 * **This is not an auth bypass, and that distinction is the whole design.** The
 * server's verification is untouched -- signature, freshness, owner check, all
 * of it. What happens here is that a genuinely valid payload is *minted*, with
 * the same bot token the server will check it against, and handed to the page
 * exactly as Telegram would. If the token in the env file is wrong, or the owner
 * id does not match, this fails the same way a stranger would.
 *
 * **It cannot reach production.** `apply: 'serve'` means the plugin does not run
 * during `vite build`, so the built `index.html` never contains the script tag
 * and the bundle never contains a stub. `test_no_dev_stub_in_the_bundle` holds
 * that to it.
 *
 * The payload is minted per page load. The server accepts it for a day and the
 * session then slides forward on its own, so a tab can stay open for as long as
 * a real Telegram panel can.
 */
function telegramForDevelopment(envFile: string): Plugin {
  return {
    name: 'sst:telegram-for-development',
    apply: 'serve',

    transformIndexHtml(html: string) {
      const token = fromDotEnv('TELEGRAM_BOT_TOKEN', envFile)
      const owner = fromDotEnv('OWNER_TELEGRAM_ID', envFile)
      if (!token || !owner) {
        // Not fatal: the dev server should still start, and the app will show
        // the same screen it shows in any browser. Said once, with the reason.
        console.warn(
          `\n  [dev] No TELEGRAM_BOT_TOKEN / OWNER_TELEGRAM_ID in ../${envFile},\n` +
            '        so the Mini App will show its "open inside Telegram" screen.\n',
        )
        return html
      }

      // The same construction the server verifies: every field except `hash`,
      // sorted, newline joined, HMAC-SHA256 under a key derived from the token.
      // `signature` is omitted rather than faked -- it belongs to Telegram's
      // Ed25519 scheme, we cannot produce a real one, and a fake would be
      // signed into the check string and rejected.
      const fields: Record<string, string> = {
        auth_date: String(Math.floor(Date.now() / 1000)),
        chat_type: 'sender',
        query_id: 'AAF_dev',
        user: JSON.stringify({
          id: Number(owner),
          first_name: 'Dev',
          username: 'dev',
          language_code: 'fa',
        }),
      }
      const checkString = Object.keys(fields)
        .sort()
        .map((key) => `${key}=${fields[key]}`)
        .join('\n')
      const secret = crypto.createHmac('sha256', 'WebAppData').update(token).digest()
      const hash = crypto.createHmac('sha256', secret).update(checkString).digest('hex')
      const initData = new URLSearchParams({ ...fields, hash }).toString()

      return {
        // Telegram's own telegram-web-app.js is removed for the dev server
        // only. It replaces window.Telegram wholesale when it loads and defines
        // `initData` as a property that will not take an assignment, so there
        // is no way to hand it a signed payload afterwards -- and everything
        // else it does outside Telegram is a fallback that logs "not supported
        // in version 6.0" anyway. The built index.html keeps it, untouched.
        html: html.replace(/\s*<script[^>]*telegram-web-app\.js[^>]*>\s*<\/script>/, ''),
        tags: [
          {
            tag: 'script',
            injectTo: 'head',
            children: `
window.Telegram = {
  WebApp: {
    initData: ${JSON.stringify(initData)},
    version: '7.0',
    platform: 'web',
    colorScheme: window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light',
    themeParams: {},
    isExpanded: true,
    viewportHeight: window.innerHeight,
    viewportStableHeight: window.innerHeight,
    ready: function () {},
    expand: function () {},
    close: function () {},
    disableVerticalSwipes: function () {},
    enableVerticalSwipes: function () {},
    setHeaderColor: function () {},
    setBackgroundColor: function () {},
    onEvent: function () {},
    offEvent: function () {},
    HapticFeedback: {
      impactOccurred: function () {},
      selectionChanged: function () {},
      notificationOccurred: function () {},
    },
  },
}
console.info('[dev] initData signed for owner ${owner}.')
`.trim(),
          },
        ],
      }
    },
  }
}

// `vite --mode vps` points the dev server at a production API reached through
// an SSH tunnel on 18080, and signs initData with that bot's token from
// ../.env.vps-dev (gitignored). It is how the Mini App is exercised against the
// real deployment in a full-size browser instead of Telegram's small webview.
export default defineConfig(({ mode }) => {
  const vps = mode === 'vps'
  const api = vps ? 'http://127.0.0.1:18080' : 'http://127.0.0.1:8080'
  return {
    plugins: [react(), tailwindcss(), telegramForDevelopment(vps ? '.env.vps-dev' : '.env')],
    resolve: {
      alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) },
    },
    // The bundle is served by FastAPI from the same origin as the API, so there
    // is no CORS surface and one HTTPS tunnel covers everything.
    build: {
      outDir: '../src/api/static/miniapp',
      emptyOutDir: true,
      // Off. It was three megabytes of `.map` beside a seven-hundred-kilobyte
      // bundle, sitting in the deploy archive and on a VPS whose network is the
      // slow part of this system -- and it publishes the commented source of
      // every module, including the comments, to anyone who asks for the URL.
      sourcemap: false,
    },
    server: {
      // IPv4 by name, not "localhost". This machine's IPv6 loopback does not
      // work, and Vite's default resolves ::1 first, so it reports "ready" on a
      // port nothing can reach.
      host: '127.0.0.1',
      port: vps ? 5174 : 5173,
      strictPort: true,
      // API calls resolve against the backend rather than the dev server. Also
      // 127.0.0.1, for the same IPv6 reason. `ws` so the live socket at
      // /api/v1/ws is proxied too -- without it the header says "offline".
      proxy: {
        '/api': { target: api, ws: true },
        '/health': api,
      },
    },
  }
})
