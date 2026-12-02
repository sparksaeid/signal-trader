/**
 * Which account a channel's signals reach, and whether that is real money.
 *
 * **This existed in the database from the first migration and had no screen.**
 * `owner_defaults` carries `default_channel_mode`, `monitoring_account_id` and
 * `trading_account_id`; a channel overrides any of them; a routing row overrides
 * that. Nothing in the Mini App could read or write a single one, so the
 * question "which account does the channel I just added actually trade on?" was
 * answerable only from psql -- on the screen whose entire job is to answer it.
 *
 * **Mode is an account selector, not a behaviour flag.** That is the server's
 * design and it is the right one: monitoring routes to the demo account,
 * trading to the live one, and the executor does exactly the same thing either
 * way -- so the code path that ran for a fortnight on demo is the code path that
 * goes live, rather than a sibling of it that has never been exercised. The old
 * control offered the raw enum values with no hint of that, which is why the
 * client read them as some inscrutable "monitor or trade" toggle.
 *
 * So the mode and the account it implies are drawn as **one control**. Choosing
 * "live" immediately shows which live account, because those are not two
 * decisions -- the second is the whole content of the first.
 */

import { motion } from 'motion/react'

import { Chip, ChipGroup } from '@/components/ui/Badge'
import { Card, Row } from '@/components/ui/Surface'
import { cn } from '@/design/cn'
import { spring } from '@/design/motion'
import { labelFor, useEnums } from '@/shared/api/enums'
import type { Account } from '@/shared/api/types'
import { useCopy } from '@/shared/i18n/useCopy'

/** Monitoring routes to a demo account, trading to a live one. */
export type Mode = 'monitoring' | 'trading'

/**
 * Which accounts a mode may use.
 *
 * `paper` is a real adapter the scripts can still reach, and it is deliberately
 * not offered here: the client trades on an exchange demo or on an exchange
 * live account, and a third kind on this screen is a question nobody asked.
 */
export function accountsFor(accounts: Account[] | undefined, mode: Mode): Account[] {
  const wanted = mode === 'trading' ? 'live' : 'testnet'
  return (accounts ?? []).filter((account) => account.environment === wanted)
}

export function accountLabel(accounts: Account[] | undefined, id: number | null): string | null {
  if (id === null) return null
  return accounts?.find((account) => account.account_id === id)?.label ?? null
}

/**
 * The mode, and the account that mode resolves to.
 *
 * `value` is the mode; `accountId` is whichever of the two account fields that
 * mode reads. The caller owns the mapping back onto
 * `monitoring_account_id`/`trading_account_id`, because those are two columns
 * and only the caller knows which row it is writing.
 */
export function ModeAndAccount({
  mode,
  accountId,
  accounts,
  onModeChange,
  onAccountChange,
  disabled = false,
}: {
  mode: Mode
  accountId: number | null
  accounts: Account[] | undefined
  onModeChange: (next: Mode) => void
  onAccountChange: (next: number) => void
  disabled?: boolean
}) {
  const c = useCopy()
  const { data: catalogue } = useEnums()
  const choices = accountsFor(accounts, mode)
  const live = mode === 'trading'

  return (
    <div className={cn('space-y-3', disabled && 'pointer-events-none opacity-50')}>
      <div className="space-y-1.5">
        <p className="text-fg-dim text-xs">{c.t('settings.routing.mode')}</p>
        <ChipGroup
          value={mode}
          onChange={(next: string) => onModeChange(next as Mode)}
          options={[
            // The words come from `/meta/enums`, in both languages, like every
            // other enum in this client. A copy key here would be a second
            // Persian for "monitoring", kept in step with `labels.py` by hand.
            {
              value: 'monitoring',
              label: labelFor(catalogue, 'channel_mode', 'monitoring', c.lang),
            },
            { value: 'trading', label: labelFor(catalogue, 'channel_mode', 'trading', c.lang) },
          ]}
        />
      </div>

      {/* Said once, where the choice is made, and only when it is true. A
          warning that is always on screen stops being a warning. */}
      {live && (
        <motion.p
          initial={{ opacity: 0, y: -2 }}
          animate={{ opacity: 1, y: 0 }}
          transition={spring.snappy}
          className="bg-short-wash text-short rounded-sm px-2.5 py-1.5 text-[10px] leading-relaxed"
        >
          {c.t('settings.routing.liveWarning')}
        </motion.p>
      )}

      <div className="space-y-1.5">
        <p className="text-fg-dim text-xs">{c.t('settings.routing.account')}</p>
        {choices.length === 0 ? (
          // Not an empty picker. "Choose an account" over nothing to choose is
          // the shape that makes people tap the same control repeatedly.
          <p className="text-fg-faint bg-surface-2 rounded-md px-3 py-2.5 text-[11px] leading-relaxed">
            {c.t(live ? 'settings.routing.noneLive' : 'settings.routing.noneDemo')}
          </p>
        ) : (
          <Card>
            {choices.map((account) => (
              <Row
                key={account.account_id}
                label={account.label}
                hint={account.exchange}
                onClick={() => onAccountChange(account.account_id)}
                value={
                  account.account_id === accountId ? <Chip selected>{c.t('common.on')}</Chip> : null
                }
              />
            ))}
          </Card>
        )}
      </div>
    </div>
  )
}
