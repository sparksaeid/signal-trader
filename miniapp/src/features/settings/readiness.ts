/**
 * "Is it actually ready", from the probe that already answers it.
 *
 * **This panel used to be nine hard-coded answers.** `CHECKS` listed a database
 * that was always `ok`, a live venue that was always `warn` and an LLM that was
 * always `unknown` -- on the one screen whose entire job is to say whether the
 * bot can trade. It would have shown green on a box with no master key.
 *
 * So every row is derived. `/health/ready` reports the configuration, the
 * database and the venues; `/accounts` names the venues the owner actually has,
 * which is better than a fixed pair -- a second demo account or a renamed live
 * one appears here without anybody editing a list.
 *
 * **What the server cannot answer is not shown.** The fixture had a `clock`
 * row; nothing measures clock skew, so a green tick there was a claim the
 * system had no basis for. A missing row is honest. A green one is not.
 *
 * **Except when the missing row is the point.** Venue rows are built from the
 * owner's accounts, so an owner with no account got no venue row -- and a panel
 * that counts what it drew then reported "8 of 8 healthy, everything is ready"
 * on a system with nowhere to trade. `/health/ready` says so plainly in
 * `checks.exchanges` and this file used to ignore it. Absence is only honest
 * when the reader can tell something is absent.
 */

import type { ReadyResponse } from '@/shared/api/client'
import type { Account } from '@/shared/api/types'

export type CheckState = 'ok' | 'warn' | 'fail' | 'unknown'

export interface AdaptedCheck {
  /** Copy key under `settings.checks.*`, or `venue` for a per-account row. */
  key: string
  state: CheckState
  critical?: boolean
  /** For a venue row: the account's own label, shown instead of a copy key. */
  name?: string
  /** The venue's own words when it refused. Never paraphrased. */
  detail?: string
  /** The sentence under `settings.checks.<key>.*` when it depends on more than the state. */
  copy?: string
}

/** Which env var backs which row, so a missing one lands on the right line. */
const CONFIG_ROWS: { key: string; env: string; critical: boolean }[] = [
  { key: 'masterKey', env: 'SST_MASTER_KEY', critical: true },
  { key: 'telegram', env: 'TELETHON_SESSION_STRING', critical: true },
  { key: 'bot', env: 'TELEGRAM_BOT_TOKEN', critical: false },
  { key: 'owner', env: 'OWNER_TELEGRAM_ID', critical: true },
  { key: 'jwt', env: 'JWT_SECRET', critical: true },
]

export function adaptChecks(
  ready: ReadyResponse | undefined,
  accounts: Account[] | undefined,
  armed = false,
): AdaptedCheck[] {
  // Nothing rather than a screen of plausible ticks. "Not asked yet" and
  // "asked, and it is fine" must not look the same on this panel.
  if (!ready) return []

  const missing = new Set(ready.checks.config.missing_env)
  const rows: AdaptedCheck[] = [
    {
      key: 'db',
      // `null` means the probe could not reach the app's own pool, which is a
      // different thing from a database that answered "no".
      state:
        ready.checks.database.ok === null ? 'unknown' : ready.checks.database.ok ? 'ok' : 'fail',
      critical: true,
      detail: ready.checks.database.detail,
    },
    ...CONFIG_ROWS.map((row) => ({
      key: row.key,
      state: (missing.has(row.env) ? 'fail' : 'ok') as CheckState,
      critical: row.critical,
    })),
  ]

  // **Critical, and it took an outage to earn that.** With no model the bot
  // reads nothing: every message becomes a rejected signal, and the only clue
  // on the screen was the word "Pattern" on each card. A missing key here is as
  // total a stop as a missing venue, so it is ranked with one.
  //
  // `models` is optional on the type because a server from before this row
  // existed does not send it, and inventing a red cross for an older backend
  // would be the same lie in the other direction.
  if (ready.checks.models) {
    rows.push({
      key: 'models',
      state: ready.checks.models.ok ? 'ok' : 'fail',
      critical: true,
    })
  }

  if ((accounts ?? []).length === 0) {
    // The one row that has to exist precisely because there is nothing to
    // build it from. Critical: without a venue nothing can trade, which is a
    // harder stop than any of the configuration rows above.
    rows.push({
      // Its own key, not `venue`: a venue row is titled with the account's own
      // label, and this row exists because there is no account to name. The
      // server's `exchanges.detail` is not used -- it is operator-facing
      // English, and this panel is the one the owner reads in Persian.
      key: 'venueMissing',
      state: 'fail',
      critical: true,
    })
  }

  for (const account of accounts ?? []) {
    rows.push({
      key: 'venue',
      name: account.label,
      // Only "healthy" is a tick. Degraded and unknown are states where a
      // signal may not trade, and a green light on them is the panel telling
      // the owner a comfortable lie on the screen they opened to check.
      state:
        account.health === 'healthy'
          ? 'ok'
          : account.health === 'unhealthy'
            ? 'fail'
            : account.health === 'degraded'
              ? 'warn'
              : 'unknown',
      detail: account.health_error ?? undefined,
    })
  }

  // **The proxy is not a readiness row.** It used to be, reporting `unknown`
  // whenever it was switched off -- and off is the deliberate, correct setting
  // on the VPS, where the venue answers directly. `Readiness` lets a single
  // unknown drag the whole panel's headline to unknown and counts it out of the
  // total, so the one configuration the box actually runs made the panel say
  // "8 of 9" and refuse to call itself healthy. A row that reports a choice
  // rather than a condition does not belong on a panel whose only question is
  // "can this bot trade": whether traffic goes direct or through a proxy is
  // answered by neither a tick nor a cross.
  rows.push({
    key: 'live',
    // A choice, not a condition, so it is never what makes the panel amber.
    // It was `warn` whenever the deployment allowed live trading: on the
    // client's box that read "working, with problems -- 8 of 9 healthy" and
    // "on -- real money" before anyone had armed anything (2026-09-14). Off,
    // allowed or armed is the owner's decision, and the words say which.
    state: 'ok',
    copy: !ready.checks.trading.live_enabled ? 'off' : armed ? 'armed' : 'allowed',
  })

  return rows
}

/** Whether anything critical is failing, for the panel's own headline. */
export function blocking(checks: AdaptedCheck[]): number {
  return checks.filter((check) => check.critical && check.state === 'fail').length
}
