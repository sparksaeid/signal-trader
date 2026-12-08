/**
 * The three sheets that turn a fresh install into a working bot.
 *
 * Until these existed the buttons behind them popped a toast naming a phase
 * number, which is a developer's note shown to a client. And they are not
 * decoration: with no exchange account nothing can trade and with no channel
 * nothing arrives, so the whole system's first run went through a terminal.
 * That was the scope decision from the start -- a setup that needs SSH is a
 * setup the client cannot do, and this is the screen that makes it theirs.
 *
 * **The credential sheet is the only place in this client that handles a
 * secret.** It goes up once, encrypted at rest under a key the database does
 * not hold, and no endpoint returns it again -- so the form is write-only by
 * construction rather than by politeness, and there is nothing to pre-fill.
 *
 * **The channel picker is a list, not a text box.** A private channel has no
 * username to type, and the account already being a member is exactly what
 * makes it readable. Typing is the fallback the server still accepts; tapping
 * is the route.
 */

import { useEffect, useMemo, useState } from 'react'

import { Badge, ChipGroup } from '@/components/ui/Badge'
import { Button } from '@/components/ui/Button'
import { Field } from '@/components/ui/Field'
import { Sheet } from '@/components/ui/Sheet'
import { Skeleton } from '@/components/ui/Skeleton'
import { EmptyState } from '@/components/ui/States'
import { Card, Row } from '@/components/ui/Surface'
import { useToast } from '@/components/ui/Toast'
import { ApiError } from '@/shared/api/client'
import { accountLabel, type Mode } from '@/features/settings/Routing'
import { labelFor, useEnums } from '@/shared/api/enums'
import {
  useAccounts,
  useAddAccount,
  useAddChannel,
  useChannels,
  useDefaults,
  useDeleteChannel,
  useDetachChannelRules,
  useDialogs,
  useUpdateChannel,
  useVenues,
} from '@/shared/api/queries'
import type { AccountCreate, Channel } from '@/shared/api/types'
import { useCopy } from '@/shared/i18n/useCopy'

/** The server's sentence when it refuses, or a generic one when it could not. */
function why(error: unknown, fallback: string): string {
  return error instanceof ApiError ? error.message : fallback
}

// ---------------------------------------------------------------- accounts

/**
 * Venues the Mini App does not offer in this sheet, though the system supports
 * them.
 *
 * `paper` because it is a test adapter, and `mt5` because a hosted terminal
 * takes a login, a trading password and a server -- not API keys. The MT5
 * account form lives in the access panel, where the credential is encrypted
 * with row-bound AAD and the bridge provisions the terminal.
 */
const HIDDEN_VENUES = new Set(['paper', 'mt5'])

export function AddAccountSheet({ open, onClose }: { open: boolean; onClose: () => void }) {
  const c = useCopy()
  const toast = useToast()
  const add = useAddAccount()
  const { data: venues } = useVenues()
  const { data: catalogue } = useEnums()

  const [kind, setKind] = useState<'exchange' | 'mt5'>('exchange')
  const [label, setLabel] = useState('')
  const [exchange, setExchange] = useState('bingx')
  const [environment, setEnvironment] = useState('testnet')
  const [apiKey, setApiKey] = useState('')
  const [apiSecret, setApiSecret] = useState('')
  const [passphrase, setPassphrase] = useState('')
  const [login, setLogin] = useState('')
  const [password, setPassword] = useState('')
  const [server, setServer] = useState('')
  const isMt5 = kind === 'mt5'

  // Paper is built, tested and reachable from the scripts; it is hidden here
  // on purpose. The owner's question on day one is "does this trade my signals
  // on my exchange", and a third option called "paper simulator" beside a demo
  // account and a live one is one distinction too many to explain at the
  // moment somebody is trying to connect their first key. Deleting it would
  // throw away a working venue -- this is one filter, and removing it is how
  // it comes back.
  const offered = (venues?.venues ?? []).filter((v) => !HIDDEN_VENUES.has(v.code))
  const venue = offered.find((v) => v.code === exchange) ?? offered[0]
  // Which secrets this venue wants, from the server. BingX takes two; a venue
  // that wants a passphrase says so here rather than in a hardcoded branch.
  const wantsPassphrase = Boolean(venue?.credential_fields.some((f) => f.name === 'passphrase'))

  const complete =
    label.trim() !== '' &&
    (isMt5
      ? login.trim() !== '' && password.trim() !== '' && server.trim() !== ''
      : apiKey.trim() !== '' &&
        apiSecret.trim() !== '' &&
        (!wantsPassphrase || passphrase.trim() !== ''))

  const reset = () => {
    setLabel('')
    setApiKey('')
    setApiSecret('')
    setPassphrase('')
    setLogin('')
    setPassword('')
    setServer('')
  }

  const submit = () => {
    const body: AccountCreate = isMt5
      ? {
          label: label.trim(),
          exchange: 'mt5',
          environment,
          venue_kind: 'mt5',
          login: Number(login),
          password,
          server: server.trim(),
        }
      : {
          label: label.trim(),
          exchange,
          environment,
          api_key: apiKey.trim(),
          api_secret: apiSecret.trim(),
          ...(wantsPassphrase ? { passphrase: passphrase.trim() } : {}),
        }
    add.mutate(body, {
      onSuccess: () => {
        toast.success(c.t('settings.addAccount.added'))
        reset()
        onClose()
      },
      // The venue's own words. "Incorrect apiKey" and "IP not allowed" send
      // an operator to completely different places.
      onError: (error) => toast.error(why(error, c.t('states.errorBody'))),
    })
  }

  return (
    <Sheet
      open={open}
      onClose={onClose}
      title={c.t('settings.addAccount.title')}
      footer={
        <Button block variant="primary" disabled={!complete || add.isPending} onClick={submit}>
          {add.isPending
            ? isMt5
              ? c.t('settings.addAccount.connecting')
              : c.t('settings.addAccount.checking')
            : c.t('settings.addAccount.submit')}
        </Button>
      }
    >
      <div className="space-y-4">
        <div className="space-y-1.5">
          <p className="text-fg-dim text-xs">{c.t('settings.addAccount.kind')}</p>
          <ChipGroup
            value={kind}
            onChange={(value) => setKind(value === 'mt5' ? 'mt5' : 'exchange')}
            options={[
              { value: 'exchange', label: c.t('settings.addAccount.kindExchange') },
              { value: 'mt5', label: c.t('settings.addAccount.kindMt5') },
            ]}
          />
        </div>

        <Field
          label={c.t('settings.addAccount.label')}
          hint={c.t('settings.addAccount.labelHint')}
          value={label}
          onChange={setLabel}
        />

        {isMt5 ? (
          <>
            <p className="text-fg-faint text-[10px] leading-relaxed">
              {c.t('settings.addAccount.mt5Hint')}
            </p>
            <Field
              label={c.t('settings.addAccount.mt5Login')}
              value={login}
              onChange={setLogin}
              inputMode="numeric"
            />
            <Field
              label={c.t('settings.addAccount.mt5Password')}
              value={password}
              onChange={setPassword}
              secret
            />
            <Field
              label={c.t('settings.addAccount.mt5Server')}
              value={server}
              onChange={setServer}
              placeholder="AronMarkets-Demo"
            />
            <div className="space-y-1.5">
              <p className="text-fg-dim text-xs">{c.t('settings.addAccount.environment')}</p>
              <ChipGroup
                value={environment}
                onChange={setEnvironment}
                options={['testnet', 'live'].map((env) => ({
                  value: env,
                  label: labelFor(catalogue, 'environment', env, c.lang),
                }))}
              />
              {environment !== 'live' ? (
                <p className="text-fg-faint text-[10px] leading-relaxed">
                  {c.t('settings.addAccount.demoFirst')}
                </p>
              ) : null}
            </div>
          </>
        ) : (
          <>
            {venue && offered.length > 1 ? (
              <div className="space-y-1.5">
                <p className="text-fg-dim text-xs">{c.t('settings.addAccount.venue')}</p>
                <ChipGroup
                  value={exchange}
                  onChange={setExchange}
                  options={offered.map((v) => ({
                    value: v.code,
                    label: c.lang === 'en' ? v.en : v.fa,
                  }))}
                />
              </div>
            ) : null}

            <div className="space-y-1.5">
              <p className="text-fg-dim text-xs">{c.t('settings.addAccount.environment')}</p>
              <ChipGroup
                value={environment}
                onChange={setEnvironment}
                options={(venue?.environments ?? []).map((env) => ({
                  value: env,
                  label: labelFor(catalogue, 'environment', env, c.lang),
                }))}
              />
              {environment !== 'live' ? (
                <p className="text-fg-faint text-[10px] leading-relaxed">
                  {c.t('settings.addAccount.demoFirst')}
                </p>
              ) : null}
            </div>

            <Field
              label={c.t('settings.addAccount.apiKey')}
              value={apiKey}
              onChange={setApiKey}
              secret
            />
            <Field
              label={c.t('settings.addAccount.apiSecret')}
              value={apiSecret}
              onChange={setApiSecret}
              secret
            />
            {wantsPassphrase ? (
              <Field
                label={c.t('settings.addAccount.passphrase')}
                value={passphrase}
                onChange={setPassphrase}
                secret
              />
            ) : null}

            <p className="text-fg-faint text-[10px] leading-relaxed">
              {c.t('settings.addAccount.secrecy')}
            </p>
          </>
        )}
      </div>
    </Sheet>
  )
}

// ---------------------------------------------------------------- channels

export function AddChannelSheet({ open, onClose }: { open: boolean; onClose: () => void }) {
  const c = useCopy()
  const toast = useToast()
  // Only asked for once the sheet is open: it costs a round trip to Telegram.
  const { data: dialogs, isLoading, error } = useDialogs(open)
  const add = useAddChannel()
  const [pending, setPending] = useState<number | null>(null)
  const [query, setQuery] = useState('')

  // A long dialog list is normal: one owner had 217 channels. Clear the filter
  // on close so the next open starts from the whole list.
  useEffect(() => {
    if (!open) setQuery('')
  }, [open])

  const visible = useMemo(() => {
    const needle = query.trim().normalize('NFKC').toLowerCase()
    if (!needle) return dialogs ?? []
    return (dialogs ?? []).filter(
      (dialog) =>
        dialog.title.normalize('NFKC').toLowerCase().includes(needle) ||
        (dialog.username ?? '').normalize('NFKC').toLowerCase().includes(needle),
    )
  }, [dialogs, query])

  const choose = (tgChatId: number, title: string) => {
    setPending(tgChatId)
    add.mutate(
      { tg_chat_id: tgChatId },
      {
        onSuccess: () => toast.success(c.t('settings.addChannel.added', { title })),
        onError: (err) => toast.error(why(err, c.t('states.errorBody'))),
        onSettled: () => setPending(null),
      },
    )
  }

  return (
    <Sheet open={open} onClose={onClose} title={c.t('settings.addChannel.title')}>
      {isLoading ? (
        <div className="space-y-2">
          {[0, 1, 2].map((i) => (
            <Skeleton key={i} className="h-14 w-full rounded-md" />
          ))}
        </div>
      ) : error ? (
        // 503 here means the Telegram session is not running, which is a
        // different thing from "you are in no channels" and must not look
        // like it.
        <EmptyState
          title={c.t('settings.addChannel.offline')}
          body={c.t('settings.addChannel.offlineBody')}
        />
      ) : !dialogs || dialogs.length === 0 ? (
        <EmptyState
          title={c.t('settings.addChannel.empty')}
          body={c.t('settings.addChannel.emptyBody')}
        />
      ) : (
        <div className="space-y-3">
          <p className="text-fg-dim text-xs leading-relaxed">{c.t('settings.addChannel.intro')}</p>
          <Field
            label={c.t('settings.addChannel.search')}
            value={query}
            onChange={setQuery}
            placeholder={c.t('settings.addChannel.searchPlaceholder')}
          />
          {visible.length === 0 ? (
            <EmptyState
              title={c.t('settings.addChannel.noResults', { query })}
              body={c.t('settings.addChannel.noResultsBody')}
            />
          ) : (
            <Card>
              {visible.map((dialog) => (
                <Row
                  key={dialog.tg_chat_id}
                  label={
                    <span className="flex min-w-0 items-center gap-2">
                      <span className="truncate">{dialog.title}</span>
                      {dialog.is_private ? (
                        <Badge tone="neutral">{c.t('settings.addChannel.private')}</Badge>
                      ) : null}
                    </span>
                  }
                  hint={dialog.username ? `@${dialog.username}` : undefined}
                  value={
                    dialog.already_added ? (
                      <span className="text-fg-faint text-2xs">
                        {c.t('settings.addChannel.already')}
                      </span>
                    ) : pending === dialog.tg_chat_id ? (
                      <span className="text-fg-faint text-2xs">{c.t('common.saving')}</span>
                    ) : (
                      '+'
                    )
                  }
                  // Already-watched rows stay visible and stop being buttons:
                  // the list has to match what the owner sees in Telegram.
                  onClick={
                    dialog.already_added || pending !== null
                      ? undefined
                      : () => choose(dialog.tg_chat_id, dialog.title)
                  }
                />
              ))}
            </Card>
          )}
        </div>
      )}
    </Sheet>
  )
}

/**
 * One channel: where its signals go, whose rules they follow, and a way out.
 *
 * **What this replaced was three raw enum chips and two counters.** The chips
 * offered `monitoring` / `trading` / "inherit" with no hint of what any of them
 * meant, so the client read them as an inscrutable "watch or trade" toggle and
 * said so. And there was no way to remove a channel at all -- a mistake made in
 * the picker was permanent from the Mini App.
 *
 * **Mode is an account selector.** Monitoring routes to a demo account, trading
 * to a live one, and the executor does the same thing either way. Drawing the
 * mode without the account it resolves to hides the entire content of the
 * choice, so they are one control here -- see `Routing.tsx`.
 *
 * **Rules are a two-way switch, not a form.** A channel either follows the
 * owner's defaults -- and goes on following them as those change -- or it holds
 * its own copy. The copy is *cloned from what the channel was already doing*, so
 * throwing the switch changes no behaviour until the owner edits something; and
 * throwing it back leaves the copy behind, so a channel that returns finds its
 * old settings rather than a blank sheet.
 */
export function ChannelSheet({
  channel: selected,
  onClose,
  onEditGates,
}: {
  channel: Channel | null
  onClose: () => void
  /** Opens the gates sheet on this channel's own profile. */
  onEditGates: (profileId: number, title: string, channelId: number) => void
}) {
  const c = useCopy()
  const toast = useToast()
  const update = useUpdateChannel()
  const detach = useDetachChannelRules()
  const remove = useDeleteChannel()
  const { data: accounts } = useAccounts()
  const { data: defaults } = useDefaults()
  const { data: rows } = useChannels()
  const [confirming, setConfirming] = useState(false)

  /**
   * The prop says *which* channel; the cache says what it currently is.
   *
   * **This is why the sheet had to be closed and reopened to see a change.**
   * The caller holds the tapped row in `useState`, so the object this component
   * received was a snapshot taken at the moment of the tap and never updated
   * again -- not by the optimistic write, not by the refetch, not by anything.
   * Reopening took a fresh snapshot, which is precisely why that was the only
   * gesture that worked. Re-reading the row here means every write shows up the
   * instant the cache has it.
   */
  const channel = rows?.find((row) => row.channel_id === selected?.channel_id) ?? selected

  // Rendered unmounted rather than returning null, so the sheet's exit
  // animation is not cut off when the row that opened it goes away.
  if (!channel) return null

  const patch = (body: Record<string, unknown>) =>
    update.mutate(
      { channelId: channel.channel_id, patch: body },
      {
        onSuccess: () => toast.success(c.t('settings.channel.saved')),
        onError: (error) => toast.error(why(error, c.t('states.errorBody'))),
      },
    )

  const own = channel.risk_profile_id !== null
  // The channel's own answer first, and the resolved one only when it has
  // none. Reading `effective_mode` alone looks equivalent and is not: the
  // optimistic write in `useUpdateChannel` sets `mode`, because `mode` is the
  // column the PATCH carries -- the server is the only thing that can resolve
  // `effective_mode`. So a control reading the resolved value sits still until
  // the round trip lands, which is the exact defect this sheet was reported
  // for.
  const chosen = channel.mode ?? channel.effective_mode
  const mode: Mode = chosen === 'trading' ? 'trading' : 'monitoring'
  const accountId =
    mode === 'trading'
      ? (channel.trading_account_id ?? defaults?.trading_account_id ?? null)
      : (channel.monitoring_account_id ?? defaults?.monitoring_account_id ?? null)
  const accountName = accountLabel(accounts, accountId)
  // `channelMode`, the key every other screen uses. `channel_mode` is the
  // server's enum name, not a locale key, and the sheet printed it raw:
  // "الان: enums.channel_mode.monitoring".
  const modeWord = c.t(`enums.channelMode.${mode}`)

  return (
    <Sheet open onClose={onClose} title={channel.title}>
      <div className="space-y-5">
        {/* 1. Whose rules. This is the only question this sheet asks.
            **Mode and account are not controls here, and that is the point.**
            They were, and it made this sheet a second place to set them --
            so a channel could be switched to trading here while its rules still
            came from the defaults, and the owner had two screens telling them
            different halves of one answer. Mode, account, the eleven gates and
            the target shares are one set of settings; a channel either follows
            the owner's or has its own, and either way they are edited in one
            place. What is left here is the switch between those two, and the
            line below reporting what it currently resolves to. */}
        <section className="space-y-2">
          <p className="text-fg text-xs font-medium">{c.t('settings.gates.title')}</p>
          <ChipGroup
            value={own ? 'own' : 'follow'}
            onChange={(next: string) => {
              if (next === 'own') {
                if (own) return
                detach.mutate(channel.channel_id, {
                  onError: (error) => toast.error(why(error, c.t('states.errorBody'))),
                })
                return
              }
              // The cloned profile row is left behind on purpose: coming back
              // restores what the owner had rather than starting over.
              if (own) patch({ risk_profile_id: null, mode: null })
            }}
            options={[
              { value: 'follow', label: c.t('settings.channel.follows') },
              { value: 'own', label: c.t('settings.channel.ownRules') },
            ]}
          />
          <p className="text-fg-faint text-[10px] leading-relaxed">
            {c.t(own ? 'settings.channel.ownRulesHint' : 'settings.channel.followsHint')}
          </p>
          {own && channel.risk_profile_id !== null && (
            <Card>
              <Row
                label={c.t('settings.channel.gates')}
                hint={c.t('settings.channel.gatesHint')}
                onClick={() =>
                  onEditGates(channel.risk_profile_id as number, channel.title, channel.channel_id)
                }
              />
            </Card>
          )}

          {/* Reported, not set. "Which account does this actually reach" is the
              question somebody opens this sheet with, and it is answerable here
              without turning the answer back into a second control. */}
          <p className="text-fg-faint text-[10px] leading-relaxed">
            {accountName
              ? c.t('settings.channel.effective', { mode: modeWord, account: accountName })
              : c.t('settings.channel.effectiveNoAccount', { mode: modeWord })}
          </p>
        </section>

        {/* 3. On or off, and what it has seen. */}
        <section className="space-y-2">
          <p className="text-fg text-xs font-medium">{c.t('settings.channel.stats')}</p>
          <Card>
            <Row
              label={c.t('settings.channel.enabled')}
              hint={c.t('settings.channel.enabledHint')}
              value={
                <Button
                  size="sm"
                  variant={channel.is_enabled ? 'primary' : 'ghost'}
                  onClick={() => patch({ is_enabled: !channel.is_enabled })}
                >
                  {c.t(channel.is_enabled ? 'common.on' : 'common.off')}
                </Button>
              }
            />
            <Row
              label={c.t('settings.channel.messages')}
              value={<span className="tnum">{c.n(channel.messages_seen)}</span>}
            />
            <Row
              label={c.t('settings.channel.signals')}
              value={<span className="tnum">{c.n(channel.signals_parsed)}</span>}
            />
          </Card>
        </section>

        {/* 4. The way out, last and set apart. Two taps, because the row it
            removes cannot be typed back -- and the second one says what
            survives, since a position already open is not this button's to
            close. */}
        <section className="space-y-2">
          {confirming ? (
            <div className="border-short/40 bg-short-wash space-y-2.5 rounded-md border p-3">
              <p className="text-short text-xs font-medium">
                {c.t('settings.channel.deleteTitle', { title: channel.title })}
              </p>
              <p className="text-fg-dim text-[10px] leading-relaxed">
                {c.t('settings.channel.deleteBody')}
              </p>
              <div className="flex gap-2">
                <Button size="sm" variant="ghost" block onClick={() => setConfirming(false)}>
                  {c.t('common.cancel')}
                </Button>
                <Button
                  size="sm"
                  variant="destructive"
                  block
                  disabled={remove.isPending}
                  onClick={() =>
                    remove.mutate(channel.channel_id, {
                      onSuccess: () => {
                        toast.success(c.t('settings.channel.deleted'))
                        onClose()
                      },
                      onError: (error) => toast.error(why(error, c.t('states.errorBody'))),
                    })
                  }
                >
                  {c.t('settings.channel.deleteCta')}
                </Button>
              </div>
            </div>
          ) : (
            <Button size="sm" variant="ghost" block onClick={() => setConfirming(true)}>
              <span className="text-short">{c.t('settings.channel.delete')}</span>
            </Button>
          )}
        </section>
      </div>
    </Sheet>
  )
}
