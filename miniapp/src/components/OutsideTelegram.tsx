/**
 * The screen for "this is not open in Telegram", which is not an error.
 *
 * Without it, every tab showed the same red "something went wrong" with a retry
 * button -- and both halves of that were wrong. Nothing went wrong: the app is
 * simply somewhere it cannot identify who is using it, because Telegram is what
 * signs `initData` and a plain browser has none. And retrying cannot help,
 * because nothing about pressing it again produces a signature.
 *
 * **A failure the reader cannot act on and a state they can are different
 * screens.** Showing an error tone for an expected state teaches somebody to
 * distrust the error tone, and then the day something is really broken it reads
 * as more of the same. So this is calm, says what is happening, and says what
 * to do -- and there is no retry button, because there is nothing to retry.
 *
 * The bot is unnamed here on purpose. It comes from the server rather than from
 * a constant, so a screenshot of this screen carries no username that has to be
 * kept in step with a deployment.
 */

import { useCopy } from '@/shared/i18n/useCopy'

export function OutsideTelegram() {
  const c = useCopy()

  return (
    <div className="bg-bg flex min-h-dvh flex-col items-center justify-center px-8 text-center">
      <span
        className="bg-accent-wash text-accent mb-5 grid size-14 place-items-center rounded-2xl"
        aria-hidden
      >
        <svg viewBox="0 0 24 24" className="size-7" fill="none" stroke="currentColor">
          <path
            d="M21.5 4.5 2.8 11.3c-.9.3-.9 1.6.1 1.9l4.6 1.4 1.7 5.1c.3.8 1.3 1 1.9.3l2.4-2.6 4.7 3.5c.7.5 1.7.1 1.9-.7l3-14.4c.2-.9-.7-1.6-1.6-1.3Z"
            strokeWidth="1.6"
            strokeLinejoin="round"
          />
          <path d="m8.3 14.3 9.6-7.1-7.4 8.5" strokeWidth="1.6" strokeLinejoin="round" />
        </svg>
      </span>

      <h1 className="mb-2 text-lg font-semibold">{c.t('outside.title')}</h1>
      <p className="text-fg-dim max-w-xs text-sm leading-relaxed text-balance">
        {c.t('outside.body')}
      </p>

      <p className="text-fg-faint mt-6 max-w-xs text-xs leading-relaxed text-balance">
        {c.t('outside.why')}
      </p>
    </div>
  )
}
