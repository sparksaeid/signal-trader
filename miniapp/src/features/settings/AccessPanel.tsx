/**
 * Account and access: the multi-tenant half of the settings tab.
 *
 * A subscriber needs three things before a signal can do anything: a Telegram
 * session, at least one channel, and an execution account -- plus a live
 * subscription. Those are the rows at the top of this panel, because they are
 * the answer to "why did nothing happen" and they must be visible before the
 * risk rules.
 */

import { useState } from 'react'
import { useTranslation } from 'react-i18next'

import { Badge, Dot } from '@/components/ui/Badge'
import { Button } from '@/components/ui/Button'
import { Field } from '@/components/ui/Field'
import { Sheet } from '@/components/ui/Sheet'
import { Card, Row } from '@/components/ui/Surface'
import { Skeleton } from '@/components/ui/Skeleton'
import { useToast } from '@/components/ui/Toast'
import {
  useAccounts,
  useAddAccount,
  useAddTelegramChannel,
  useAdminChangeSubscription,
  useAdminPlans,
  useAdminUsers,
  useChannels,
  useDisconnectTelegram,
  useMe,
  useRiskProfiles,
  useStartTelegramLogin,
  useSubscription,
  useTelegramChannels,
  useTelegramSession,
  useVerifyTelegramLogin,
} from '@/shared/api/queries'
import { ApiError } from '@/shared/api/client'

function why(error: unknown, fallback: string): string {
  return error instanceof ApiError ? error.message : fallback
}

export function AccessPanel() {
  const { t } = useTranslation()
  const me = useMe()
  const subscription = useSubscription()
  const session = useTelegramSession()
  const accounts = useAccounts()
  const channels = useChannels()
  const profiles = useRiskProfiles()

  const [sheet, setSheet] = useState<
    'telegram' | 'mt5' | 'channels' | 'subscription' | 'admin' | null
  >(null)

  const isAdmin = me.data?.owner.role === 'admin'

  const connected = session.data?.status === 'connected'
  const hasAccount = (accounts.data ?? []).some(
    (account) => account.exchange === 'mt5' || account.has_credentials,
  )
  const hasChannel = (channels.data ?? []).length > 0
  const hasRisk = (profiles.data ?? []).length > 0
  const canTrade =
    subscription.data?.entitlements?.can_trade ?? me.data?.entitlements?.can_trade ?? true
  const days =
    subscription.data?.entitlements?.days_remaining ?? me.data?.entitlements?.days_remaining ?? 0
  const planName = subscription.data?.plan
    ? subscription.data.plan.name_en
    : (subscription.data?.status ?? '—')

  return (
    <>
      <Card className="p-4">
        <div className="mb-3 flex items-center justify-between">
          <div>
            <p className="text-sm font-semibold">{t('access.title')}</p>
            <p className="text-fg-faint mt-1 text-2xs leading-relaxed">{t('access.subtitle')}</p>
          </div>
          {canTrade ? (
            <Badge tone="accent">{t('access.active')}</Badge>
          ) : (
            <Badge tone="warn">{t('access.inactive')}</Badge>
          )}
        </div>

        <div className="space-y-1">
          <CheckRow
            ok={connected}
            label={t('access.telegram')}
            detail={
              connected
                ? (session.data?.phone_masked ?? t('access.connected'))
                : t('access.notConnected')
            }
            action={t('access.manage')}
            onClick={() => setSheet('telegram')}
          />
          <CheckRow
            ok={hasChannel}
            label={t('access.channels')}
            detail={hasChannel ? String((channels.data ?? []).length) : t('access.noneYet')}
            action={t('access.manage')}
            onClick={() => setSheet('channels')}
          />
          <CheckRow
            ok={hasAccount}
            label={t('access.accounts')}
            detail={hasAccount ? String((accounts.data ?? []).length) : t('access.noneYet')}
            action={t('access.manage')}
            onClick={() => setSheet('mt5')}
          />
          <CheckRow
            ok={hasRisk}
            label={t('access.risk')}
            detail={hasRisk ? t('access.reviewed') : t('access.notReviewed')}
            action={t('access.open')}
            onClick={() => setSheet(null)}
          />
        </div>

        <div className="border-line/60 mt-3 border-t pt-3">
          <Row
            label={t('access.subscription')}
            value={
              canTrade ? `${planName} · ${t('access.daysLeft', { n: days })}` : t('access.expired')
            }
            onClick={() => setSheet('subscription')}
          />
          {isAdmin && (
            <Row
              label={t('access.admin')}
              value={t('access.users')}
              onClick={() => setSheet('admin')}
            />
          )}
        </div>

        {!canTrade && (
          <p className="text-warn mt-2 text-2xs leading-relaxed">{t('access.expiredHint')}</p>
        )}
        {me.isLoading && <Skeleton height={20} className="mt-3" />}
      </Card>

      <TelegramSheet open={sheet === 'telegram'} onClose={() => setSheet(null)} />
      <ChannelsSheet
        open={sheet === 'channels'}
        onClose={() => setSheet(null)}
        connected={connected}
      />
      <Mt5Sheet open={sheet === 'mt5'} onClose={() => setSheet(null)} />
      <AdminSheet open={sheet === 'admin'} onClose={() => setSheet(null)} />
      <Sheet
        open={sheet === 'subscription'}
        onClose={() => setSheet(null)}
        title={t('access.subscription')}
      >
        <div className="space-y-3 px-1 pb-4">
          <Row label={t('access.status')} value={subscription.data?.status ?? '—'} />
          <Row
            label={t('access.periodEnd')}
            value={subscription.data?.period_end?.slice(0, 10) ?? '—'}
          />
          <Row
            label={t('access.limits')}
            value={
              subscription.data?.entitlements
                ? `${subscription.data.entitlements.max_accounts} / ${subscription.data.entitlements.max_channels}`
                : '—'
            }
          />
          <p className="text-fg-faint text-2xs leading-relaxed">{t('access.renewHint')}</p>
        </div>
      </Sheet>
    </>
  )
}

function CheckRow({
  ok,
  label,
  detail,
  action,
  onClick,
}: {
  ok: boolean
  label: string
  detail: string
  action: string
  onClick: () => void
}) {
  return (
    <button
      type="button"
      className="hover:bg-surface-2 flex w-full items-center gap-2 rounded-lg px-1 py-2 text-start transition-colors"
      onClick={onClick}
    >
      <Dot tone={ok ? 'long' : 'warn'} />
      <span className="min-w-0 flex-1">
        <span className="block truncate text-sm">{label}</span>
        <span className="text-fg-faint block truncate text-2xs">{detail}</span>
      </span>
      <span className="text-fg-faint text-2xs">{action}</span>
    </button>
  )
}

function TelegramSheet({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { t } = useTranslation()
  const toast = useToast()
  const session = useTelegramSession()
  const start = useStartTelegramLogin()
  const verify = useVerifyTelegramLogin()
  const disconnect = useDisconnectTelegram()

  const [phone, setPhone] = useState('')
  const [code, setCode] = useState('')
  const [password, setPassword] = useState('')
  const [loginId, setLoginId] = useState<string | null>(null)
  const [needsPassword, setNeedsPassword] = useState(false)

  const connected = session.data?.status === 'connected'

  const requestCode = () => {
    start.mutate(phone, {
      onSuccess: (data) => setLoginId(data.login_id),
      onError: (error) => {
        const reason = error instanceof ApiError ? error.detail?.reason : undefined
        toast.show({
          message:
            reason === 'invalid_phone' ? t('access.invalidPhone') : why(error, t('access.failed')),
        })
      },
    })
  }

  const submit = () => {
    if (!loginId) return
    verify.mutate(
      { login_id: loginId, code, password: password || undefined },
      {
        onSuccess: (data) => {
          if (data.status === 'PASSWORD_REQUIRED') {
            setNeedsPassword(true)
            return
          }
          toast.success(t('access.connected'))
          setCode('')
          setPassword('')
          setLoginId(null)
          setNeedsPassword(false)
          onClose()
        },
        onError: (error) => toast.show({ message: why(error, t('access.failed')) }),
      },
    )
  }

  return (
    <Sheet open={open} onClose={onClose} title={t('access.telegram')}>
      <div className="space-y-3 px-1 pb-4">
        {connected ? (
          <>
            <p className="text-sm">{t('access.telegramConnectedBody')}</p>
            <Row label={t('access.phone')} value={session.data?.phone_masked ?? '—'} />
            <Button
              variant="destructive"
              onClick={() =>
                disconnect.mutate(undefined, {
                  onSuccess: () => {
                    toast.success(t('access.disconnected'))
                    onClose()
                  },
                  onError: (error) => toast.show({ message: why(error, t('access.failed')) }),
                })
              }
            >
              {t('access.disconnect')}
            </Button>
          </>
        ) : loginId ? (
          <>
            <p className="text-fg-faint text-2xs leading-relaxed">{t('access.codeHint')}</p>
            <Field label={t('access.code')} value={code} onChange={setCode} inputMode="numeric" />
            {needsPassword && (
              <Field
                label={t('access.password2fa')}
                value={password}
                onChange={setPassword}
                secret
              />
            )}
            <Button onClick={submit} disabled={!code.trim() || verify.isPending}>
              {t('access.verify')}
            </Button>
          </>
        ) : (
          <>
            <p className="text-fg-faint text-2xs leading-relaxed">{t('access.telegramHint')}</p>
            <p className="text-fg-faint text-2xs leading-relaxed">{t('access.phoneHint')}</p>
            <Field
              label={t('access.phone')}
              value={phone}
              onChange={setPhone}
              inputMode="tel"
              placeholder="+989121234567"
            />
            <Button onClick={requestCode} disabled={!phone.trim() || start.isPending}>
              {t('access.sendCode')}
            </Button>
          </>
        )}
      </div>
    </Sheet>
  )
}

function ChannelsSheet({
  open,
  onClose,
  connected,
}: {
  open: boolean
  onClose: () => void
  connected: boolean
}) {
  const { t } = useTranslation()
  const toast = useToast()
  const dialogs = useTelegramChannels(open && connected)
  const add = useAddTelegramChannel()

  return (
    <Sheet open={open} onClose={onClose} title={t('access.channels')}>
      <div className="space-y-2 px-1 pb-4">
        {!connected ? (
          <p className="text-fg-faint text-sm">{t('access.connectFirst')}</p>
        ) : dialogs.isLoading ? (
          <Skeleton height={120} />
        ) : (dialogs.data ?? []).length === 0 ? (
          <p className="text-fg-faint text-sm">{t('access.noChannels')}</p>
        ) : (
          (dialogs.data ?? []).map((dialog) => (
            <div
              key={dialog.tg_chat_id}
              className="border-line/60 flex items-center justify-between gap-3 border-b py-2 last:border-0"
            >
              <div className="min-w-0">
                <p className="truncate text-sm">
                  {dialog.title ?? dialog.username ?? dialog.tg_chat_id}
                </p>
                <p className="text-fg-faint truncate text-2xs">
                  {dialog.username ? `@${dialog.username}` : t('access.private')}
                </p>
              </div>
              <Button
                size="sm"
                variant={dialog.already_added ? 'ghost' : 'secondary'}
                disabled={dialog.already_added || add.isPending}
                onClick={() =>
                  add.mutate(
                    { tg_chat_id: dialog.tg_chat_id, mode: 'monitoring' },
                    {
                      onSuccess: () => toast.success(t('access.added')),
                      onError: (error) => toast.show({ message: why(error, t('access.failed')) }),
                    },
                  )
                }
              >
                {dialog.already_added ? t('access.added') : t('access.add')}
              </Button>
            </div>
          ))
        )}
      </div>
    </Sheet>
  )
}

function Mt5Sheet({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { t } = useTranslation()
  const toast = useToast()
  const add = useAddAccount()

  const [label, setLabel] = useState('')
  const [login, setLogin] = useState('')
  const [password, setPassword] = useState('')
  const [server, setServer] = useState('')
  const [environment, setEnvironment] = useState('testnet')

  const complete = label.trim() && login.trim() && password.trim() && server.trim()

  return (
    <Sheet open={open} onClose={onClose} title={t('access.addMt5')}>
      <div className="space-y-3 px-1 pb-4">
        <p className="text-fg-faint text-2xs leading-relaxed">{t('access.mt5Hint')}</p>
        <Field label={t('access.label')} value={label} onChange={setLabel} />
        <Field label={t('access.login')} value={login} onChange={setLogin} inputMode="numeric" />
        <Field label={t('access.password')} value={password} onChange={setPassword} secret />
        <Field label={t('access.server')} value={server} onChange={setServer} />
        <div className="flex gap-2">
          <Button
            size="sm"
            variant={environment === 'testnet' ? 'primary' : 'secondary'}
            onClick={() => setEnvironment('testnet')}
          >
            {t('access.demo')}
          </Button>
          <Button
            size="sm"
            variant={environment === 'live' ? 'primary' : 'secondary'}
            onClick={() => setEnvironment('live')}
          >
            {t('access.live')}
          </Button>
        </div>
        <Button
          disabled={!complete || add.isPending}
          onClick={() =>
            add.mutate(
              {
                label: label.trim(),
                exchange: 'mt5',
                environment,
                venue_kind: 'mt5',
                login: Number(login),
                password,
                server: server.trim(),
              },
              {
                onSuccess: () => {
                  toast.success(t('access.saved'))
                  setLabel('')
                  setLogin('')
                  setPassword('')
                  setServer('')
                  onClose()
                },
                onError: (error) => toast.show({ message: why(error, t('access.failed')) }),
              },
            )
          }
        >
          {t('access.save')}
        </Button>
      </div>
    </Sheet>
  )
}

/**
 * Manual activation, for the operator.
 *
 * v1 has no payment gateway, so the admin is the gateway: they find the user,
 * grant or extend a plan, and can suspend an account without touching SQL. The
 * panel is deliberately not a sixth tab -- the five-tab shape is the product --
 * and it is rendered only when the server said this account is an admin, which
 * is the same fact `AdminDep` re-checks on every request.
 */
function AdminSheet({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { t } = useTranslation()
  const toast = useToast()
  const users = useAdminUsers()
  const plans = useAdminPlans()
  const change = useAdminChangeSubscription()
  const [expanded, setExpanded] = useState<number | null>(null)

  const apply = (
    ownerId: number,
    planCode: string,
    action: 'GRANT' | 'EXTEND' | 'SUSPEND' | 'REACTIVATE',
  ) => {
    change.mutate(
      { owner_id: ownerId, plan_code: planCode, action },
      {
        onSuccess: () => toast.success(t('access.updated')),
        onError: (error) => toast.show({ message: why(error, t('access.failed')) }),
      },
    )
  }

  const paidPlans = (plans.data ?? []).filter((plan) => plan.is_active && !plan.is_trial)

  return (
    <Sheet open={open} onClose={onClose} title={t('access.admin')}>
      <div className="space-y-2 px-1 pb-4">
        {users.isLoading ? (
          <Skeleton height={120} />
        ) : (users.data ?? []).length === 0 ? (
          <p className="text-fg-faint text-sm">{t('access.noUsers')}</p>
        ) : (
          (users.data ?? []).map((user) => {
            const isOpen = expanded === user.owner.id
            const planCode = user.plan_code
            return (
              <div key={user.owner.id} className="border-line/60 border-b py-2 last:border-0">
                <button
                  type="button"
                  className="hover:bg-surface-2 flex w-full items-center justify-between gap-2 rounded-lg px-1 py-1 text-start transition-colors"
                  onClick={() => setExpanded(isOpen ? null : user.owner.id)}
                >
                  <span className="min-w-0">
                    <span className="block truncate text-sm">
                      {user.owner.first_name || user.owner.username || `#${user.owner.id}`}
                    </span>
                    <span className="text-fg-faint block truncate text-2xs">
                      {user.plan_code
                        ? `${user.plan_code} · ${user.subscription_status ?? '—'}`
                        : t('access.noPlan')}
                    </span>
                  </span>
                  <span className="text-fg-faint text-2xs">
                    {user.subscription_end?.slice(0, 10) ?? '—'}
                  </span>
                </button>

                {isOpen && (
                  <div className="mt-2 flex flex-wrap gap-2 px-1">
                    {paidPlans.map((plan) => (
                      <Button
                        key={plan.code}
                        size="sm"
                        variant="secondary"
                        disabled={change.isPending}
                        onClick={() =>
                          apply(user.owner.id, plan.code, user.plan_code ? 'EXTEND' : 'GRANT')
                        }
                      >
                        {t(user.plan_code ? 'access.extend' : 'access.grant', {
                          plan: plan.name_en,
                        })}
                      </Button>
                    ))}
                    {planCode && user.subscription_status !== 'suspended' && (
                      <Button
                        size="sm"
                        variant="destructive"
                        disabled={change.isPending}
                        onClick={() => apply(user.owner.id, planCode, 'SUSPEND')}
                      >
                        {t('access.suspend')}
                      </Button>
                    )}
                    {planCode && user.subscription_status === 'suspended' && (
                      <Button
                        size="sm"
                        disabled={change.isPending}
                        onClick={() => apply(user.owner.id, planCode, 'REACTIVATE')}
                      >
                        {t('access.reactivate')}
                      </Button>
                    )}
                  </div>
                )}
              </div>
            )
          })
        )}
      </div>
    </Sheet>
  )
}
