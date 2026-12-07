/**
 * The settings tab -- where every terminal script becomes a screen.
 *
 * The client said it plainly on 2026-08-24: **they cannot use scripts, any of
 * them.** Every operator capability that exists only as a command is a
 * capability they do not have. So this tab is not a preferences page; it is the
 * whole operator surface of the system, and it is the most important screen in
 * the app for exactly that reason.
 *
 * **Its order is a safety argument, not a taxonomy.**
 *
 * 1. *Is it working* -- the preflight, which already runs at startup and printed
 *    its answer into a log the client will never read.
 * 2. *What happens if a signal arrives right now* -- the resolved route, not the
 *    stored columns. A settings screen that lists what is saved cannot answer
 *    the only question anybody actually has, and the answer is a chain: channel
 *    to mode to account, with each value's provenance.
 * 3. *Where the money is* -- accounts, their health, their capabilities, and key
 *    rotation.
 * 4. *What the rules are* -- risk profile and channels.
 * 5. *The switches that can lose money* -- last, together, behind holds.
 *
 * **The live-trading arm is the most important control in the application.**
 * Today the trading account is unset, which is why nothing can reach real money,
 * and that fact has been invisible everywhere. Here it is a panel of its own that
 * says so in words, and turning it on is a press-and-hold -- not because a tap is
 * hard, but because this is the one setting whose accident costs money.
 *
 * **Secrets are write-only.** The API answers with a fingerprint and a key
 * version, never a key, and no endpoint returns one. Not even to the owner: an
 * API that *can* return a key is an API that can leak one.
 */

import { AnimatePresence, motion } from 'motion/react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Trans } from 'react-i18next'

import { Badge, Chip, ChipGroup, Dot } from '@/components/ui/Badge'
import { Button } from '@/components/ui/Button'
import { Disclosure } from '@/components/ui/Disclosure'
import { HoldButton } from '@/components/ui/HoldButton'
import { InfoNote } from '@/components/ui/InfoNote'
import { Money, Num } from '@/components/ui/Num'
import { PullToRefresh } from '@/components/ui/PullToRefresh'
import { Readiness, type Check } from '@/components/ui/Readiness'
import { Sheet } from '@/components/ui/Sheet'
import { Stepper } from '@/components/ui/Stepper'
import { Card, Row, Screen, Section } from '@/components/ui/Surface'
import { useToast } from '@/components/ui/Toast'
import { cn } from '@/design/cn'
import { haptic } from '@/design/haptics'
import { prefersReducedMotion, respectMotion, spring, stagger } from '@/design/motion'
import { useTheme, type ThemePreference } from '@/app/theme'
import { setLanguage } from '@/shared/i18n'
import { type AdaptedAccount, adaptAccounts, adaptChannels } from '@/features/settings/adapt'
import {
  GATES,
  type GateValue,
  type GateVenue,
  editsFromTemplate,
  gatesFrom,
  hasChanges,
  patchFor,
  riskValueShape,
} from '@/features/settings/gates'
import { adaptChecks } from '@/features/settings/readiness'
import {
  type TrailChoice,
  type TrailMode,
  type TrailRule,
  choicesFor,
  choicesFrom,
  detectMode,
  parseRules,
  presetRules,
  rulesFromChoices,
  sameRules,
} from '@/features/settings/trailing'
import { ModelsSheet } from '@/features/settings/Models'
import { AccessPanel } from '@/features/settings/AccessPanel'
import { AddAccountSheet, AddChannelSheet, ChannelSheet } from '@/features/settings/Onboarding'
import { ModeAndAccount, type Mode } from '@/features/settings/Routing'
import { ApiError } from '@/shared/api/client'
import type { Channel as ServerChannel, RiskProfile } from '@/shared/api/types'
import { useEnums } from '@/shared/api/enums'
import {
  useAccounts,
  useDeleteAccount,
  useChannels,
  useArmLiveTrading,
  useUpdateChannel,
  useDefaults,
  useKillSwitch,
  useSystemState,
  useUpdateDefaults,
  useNotificationPrefs,
  useReady,
  useRefreshAll,
  useReplaceCredentials,
  useRiskProfiles,
  useSetNotificationPrefs,
  useRoutes,
  useRiskTemplates,
  useTestAccount,
  useUpdateRiskProfile,
} from '@/shared/api/queries'
import { useCopy, type Copy } from '@/shared/i18n/useCopy'
import {
  MAX_TARGETS,
  MIN_SHARE,
  MIN_TARGETS,
  addTarget,
  ceilingFor,
  equalise,
  frontLoad,
  removeTarget,
  setShare,
  total,
  type Allocation,
} from '@/features/settings/shares'

// -- fixtures until 7.4 ------------------------------------------------------

/**
 * What is checked, and how each one currently stands.
 *
 * The state is the data; the wording is not. `Readiness` takes plain
 * strings because a presentational component should not know what a
 * catalogue is, so the sentences are resolved here, at the one place that
 * has both the key and the language.
 */

/** One exchange account, as a settings row renders it. From `adapt.ts`. */
type Account = AdaptedAccount

const ENV_TONE: Record<Account['env'], 'warn' | 'neutral'> = {
  live: 'warn',
  demo: 'neutral',
  paper: 'neutral',
}

/**
 * One pre-trade rule the owner can actually change.
 *
 * A discriminated union rather than a bag of optionals: a number gate has
 * bounds and a step, a choice gate has options, and neither has the other's
 * fields. The renderer switches on `kind` and cannot reach for a `min` that a
 * choice does not have.
 */
/** Shown only until the profile arrives; never saved, never the source. */
const DEFAULT_SHARES = [40, 35, 25]

/**
 * The ladder as the server holds it, in whole percent.
 *
 * `tp_shares` crosses the wire as strings, like every other quantity in this
 * API, and the sliders are integers. A profile that has not loaded yet falls
 * back to the placeholder -- the alternative is an empty row where a number
 * belongs, which reads as "no ladder" rather than "not yet".
 */
function sharesOf(profile: RiskProfile | undefined): number[] {
  const shares = profile?.tp_shares
  if (!shares?.length) return DEFAULT_SHARES
  return shares.map((share) => Math.round(Number(share)))
}

type Panel =
  | 'routes'
  | 'key'
  | 'account'
  | 'notifications'
  | 'gates'
  | 'models'
  | 'addAccount'
  | 'addChannel'
  | null

// ---------------------------------------------------------------------------

/** A sentence if the catalogue has one, and nothing if it does not. */
function phrase(c: Copy, key: string): string | undefined {
  const text = c.t(key)
  return text === key ? undefined : text
}

export function SettingsScreen() {
  const { data: accountRows } = useAccounts()
  const { data: channelRows } = useChannels()
  const { data: routeRows } = useRoutes()
  const { data: ready } = useReady()
  const { data: system } = useSystemState()
  // The summary row counts what is on. Empty until the server answers, so it
  // reads "0 of 0" for a moment rather than a number nobody configured.
  const notifications = useNotificationPrefs().data ?? { muted: [], silenceable: [] }
  const { data: defaultsRow } = useDefaults()
  const ACCOUNTS = useMemo(() => adaptAccounts(accountRows), [accountRows])
  const CHANNELS = useMemo(
    () => adaptChannels(channelRows, routeRows, accountRows, defaultsRow),
    [channelRows, routeRows, accountRows, defaultsRow],
  )
  // Channels that read messages and have nowhere to send them: no account of
  // their own, and none in the defaults for their mode.
  const unrouted = CHANNELS.filter((channel) => channel.enabled && channel.account === '').length

  const [panel, setPanel] = useState<Panel>(null)
  //: The server's row, not the adapted one: the sheet edits `mode` and
  //: `is_enabled`, which the adapter deliberately resolves away.
  const [editing, setEditing] = useState<ServerChannel | null>(null)
  const [subject, setSubject] = useState<Account | null>(null)
  //: Set when the gates sheet was opened from a channel rather than from the
  //: defaults row, so it edits that channel's cloned profile and is titled with
  //: the channel's name. Cleared whenever the sheet is opened the ordinary way.
  const [channelGates, setChannelGates] = useState<{
    profileId: number
    title: string
    channelId: number
  } | null>(null)
  // Wired to i18n, not to component state. These chips were a `useState` that
  // highlighted itself and changed nothing -- the client's "English doesn't
  // work" was, at the top of the stack, exactly this: a control that looked
  // like it worked.
  const c = useCopy()
  /**
   * Armed, as the *server* holds it.
   *
   * This was `useState(false)`. The most consequential control in the
   * application lit up, toasted, and wrote nothing -- so an owner could arm live
   * trading, watch the panel turn amber, and be no closer to trading than
   * before. It is the system state now, and the hold writes to it.
   */
  const armLive = useArmLiveTrading()
  const liveArmed = Boolean(system?.live_trading_enabled)
  /**
   * Engaged, as the server holds it -- and the same defect as the arm above.
   *
   * The kill switch is persisted precisely so it survives a restart; a copy of
   * it in component state survived nothing and stopped nothing. The dashboard's
   * kill control has always written to the server, so the two screens disagreed
   * about whether trading was halted.
   */
  const killSwitch = useKillSwitch()
  const killed = Boolean(system?.kill_switch)
  const preference = useTheme((state) => state.preference)
  const setPreference = useTheme((state) => state.setPreference)
  const toast = useToast()
  const refresh = useRefreshAll()

  const tradingChannels = CHANNELS.filter((ch) => ch.mode === 'trading' && ch.enabled).length

  // The checks, derived from the probe and given their sentences here --
  // `Readiness` takes strings, because a presentational component should not
  // know what a catalogue is. A venue row is named by the account itself.
  const checks: Check[] = adaptChecks(ready, accountRows, liveArmed).map((check) => ({
    label: check.name ?? c.t(`settings.checks.${check.key}.label`),
    // The venue's own words when it has some -- "Incorrect apiKey" and "IP not
    // allowed" send an operator to completely different places.
    // Not every state has a sentence -- a healthy proxy needs no explanation.
    // `t` returns the key when there is none, so an absent one is filtered.
    detail: check.detail ?? phrase(c, `settings.checks.${check.key}.${check.copy ?? check.state}`),
    state: check.state,
    critical: check.critical,
  }))

  return (
    <PullToRefresh
      // Really refetches. This was a 700ms sleep and a toast that said
      // "refreshed" -- on the one gesture an owner makes because the screen
      // already looks wrong.
      onRefresh={async () => {
        await refresh()
        toast.show({ message: c.t('settings.rechecked') })
      }}
    >
      <Screen>
        {/* -- 0. account and access --------------------------------------- */}
        <Section className="pb-3">
          <AccessPanel />
        </Section>

        {/* -- 1. is it working ------------------------------------------- */}
        <Section className="pb-3">
          <Readiness checks={checks} />
        </Section>

        {/* -- 2. what happens if a signal arrives right now --------------- */}
        <Section className="pb-3">
          <Card className="p-4" onClick={() => setPanel('routes')}>
            <div className="mb-2 flex items-center justify-between">
              <span className="text-fg-dim text-xs">{c.t('settings.routes.title')}</span>
              <span className="text-fg-faint text-xs">›</span>
            </div>

            {tradingChannels === 0 ? (
              <>
                <p className="text-sm leading-relaxed">{c.t('settings.routes.noneReachLive')}</p>
                <p className="text-fg-faint mt-1.5 text-2xs leading-relaxed">
                  {/* Plural by the count, and "the monitoring account" rather than
                      "the demo account": with one channel it read "all 1
                      channels are", and it named the demo account whichever
                      account the defaults actually pointed at. */}
                  <Trans
                    i18nKey="settings.routes.allMonitoring"
                    count={CHANNELS.length}
                    values={{ count: CHANNELS.length, n: c.n(CHANNELS.length) }}
                    components={{ b: <strong /> }}
                  />
                </p>
                {unrouted > 0 && (
                  <p className="text-warn mt-1.5 text-2xs leading-relaxed">
                    {c.tn('settings.routes.unrouted', unrouted)}
                  </p>
                )}
              </>
            ) : (
              <p className="text-warn text-sm leading-relaxed">
                {c.tn('settings.routes.someTrading', tradingChannels)}
              </p>
            )}

            <div className="border-line mt-3 flex items-center gap-1.5 border-t pt-3 text-2xs">
              <span className="text-fg-faint">{c.t('settings.routes.channel')}</span>
              <span className="text-accent">←</span>
              <span className="text-fg-faint">{c.t('settings.routes.mode')}</span>
              <span className="text-accent">←</span>
              <span className="text-fg-faint">{c.t('settings.routes.account')}</span>
              <span className="text-fg-faint ms-auto">{c.t('settings.routes.seeChain')}</span>
            </div>
          </Card>
        </Section>

        {/* -- 3. where the money is --------------------------------------- */}
        <Section
          id="settings-accounts"
          title={c.t('settings.accounts')}
          action={
            <Button size="sm" variant="ghost" onClick={() => setPanel('addAccount')}>
              {c.t('common.add')}
            </Button>
          }
        >
          <div className="space-y-2.5">
            {ACCOUNTS.map((account, index) => (
              <AccountCard
                c={c}
                key={account.id}
                account={account}
                index={index}
                onOpen={() => {
                  setSubject(account)
                  setPanel('account')
                }}
              />
            ))}
          </div>
        </Section>

        {/* -- 4. what the rules are --------------------------------------- */}

        {/* One row, because there is one place the settings live.
            **Mode, account and the target shares used to be three separate
            entrances**: a "default for new channels" section here, a "share per
            target" row here, and the eleven rules behind a third. They are one
            set of settings -- the ones every channel follows until it is given
            its own -- and splitting them across three places meant a channel's
            "own settings" could only ever cover the third of them that lived
            behind this row. They are all inside the gates sheet now, which is
            what makes "this channel has its own" mean all of them. */}
        <Section id="settings-risk" title={c.t('settings.risk.title')}>
          <Card>
            <Row
              label={c.t('settings.risk.models')}
              hint={c.t('settings.risk.modelsHint')}
              onClick={() => setPanel('models')}
            />
            <Row
              label={c.t('settings.risk.gates')}
              value={c.tn('settings.risk.gatesValue', GATES.length)}
              hint={c.t('settings.risk.defaultsHint')}
              // Cleared, or this row would reopen on whichever channel's rules
              // were edited last -- the defaults edited under a channel's name.
              onClick={() => {
                setChannelGates(null)
                setPanel('gates')
              }}
            />
          </Card>
        </Section>

        <Section
          id="settings-channels"
          title={c.t('settings.channels.title')}
          action={
            <Button size="sm" variant="ghost" onClick={() => setPanel('addChannel')}>
              {c.t('common.add')}
            </Button>
          }
        >
          <Card>
            {CHANNELS.map((channel) => (
              <Row
                key={channel.id}
                label={
                  <span className="flex items-center gap-2">
                    <span className="truncate">{channel.title}</span>
                    <Badge tone={channel.mode === 'trading' ? 'long' : 'neutral'}>
                      {c.t(`enums.channelMode.${channel.mode}`)}
                    </Badge>
                  </span>
                }
                hint={c.tn('settings.channels.hint', channel.signals, {
                  account: channel.account,
                  source: c.t(`enums.source.${channel.source}`),
                })}
                value="›"
                onClick={() => {
                  const row = channelRows?.find((r) => r.channel_id === channel.id)
                  if (row) setEditing(row)
                }}
              />
            ))}
          </Card>
        </Section>

        <Section title={c.t('settings.notifications.title')}>
          <Card>
            <Row
              label={c.t('settings.notifications.which')}
              value={c.t('settings.notifications.count', {
                on: c.n(notifications.silenceable.length - notifications.muted.length),
                total: c.n(notifications.silenceable.length),
              })}
              onClick={() => setPanel('notifications')}
            />
            {/* Stacked, both of them. A row of chips beside a label leaves the
                label a sliver to live in, and English needs more of both than
                Persian does -- "Auto / Light / Dark" is half again the width of
                "خودکار / روشن / تیره". */}
            <Row
              stack
              label={c.t('settings.language')}
              value={
                <ChipGroup
                  value={c.lang}
                  onChange={(next) => setLanguage(next)}
                  options={[
                    { value: 'fa' as const, label: 'فارسی' },
                    { value: 'en' as const, label: 'English' },
                  ]}
                />
              }
            />
            <Row
              label={c.t('settings.timezone')}
              value="Asia/Tehran"
              hint={c.t('settings.timezoneHint')}
            />
            <Row
              stack
              label={c.t('settings.theme.label')}
              hint={
                preference === 'auto'
                  ? c.t('settings.theme.hintAuto')
                  : c.t('settings.theme.hintOverride')
              }
              value={
                <ChipGroup
                  value={preference}
                  onChange={setPreference}
                  options={
                    [
                      { value: 'auto', label: c.t('settings.theme.auto') },
                      { value: 'light', label: c.t('settings.theme.light') },
                      { value: 'dark', label: c.t('settings.theme.dark') },
                    ] as { value: ThemePreference; label: string }[]
                  }
                />
              }
            />
          </Card>
        </Section>

        {/* -- 5. the switches that can lose money ------------------------- */}
        <Section title={c.t('settings.danger')}>
          <div className="space-y-2.5">
            {/* The single most important control in the application. */}
            <Card className={cn('p-4', liveArmed && 'border-warn/40 bg-warn/[0.04]')}>
              <div className="mb-2 flex items-center gap-2">
                <Dot
                  tone={liveArmed ? 'warn' : 'long'}
                  label={c.t(liveArmed ? 'settings.live.armed' : 'settings.live.off')}
                />
              </div>
              <p className="text-fg-faint text-2xs leading-relaxed">
                {c.t(liveArmed ? 'settings.live.armedBody' : 'settings.live.offBody')}
              </p>
              <div className="mt-3.5 flex items-center gap-3">
                <HoldButton
                  label={c.t(liveArmed ? 'settings.live.disarm' : 'settings.live.arm')}
                  danger={!liveArmed}
                  onComplete={() => {
                    const next = !liveArmed
                    armLive.mutate(next, {
                      // After the server, never on the gesture. The whole
                      // defect here was a panel that reported a safety state
                      // nothing had granted.
                      onSuccess: () =>
                        toast.show({
                          message: c.t(
                            next ? 'settings.live.armedToast' : 'settings.live.offToast',
                          ),
                          tone: next ? 'warn' : 'success',
                        }),
                      // The server refuses when the deployment forbids live
                      // trading at all, and says so in its own words -- which
                      // is a different problem from a failed request.
                      onError: (error) =>
                        toast.error(
                          error instanceof ApiError ? error.message : c.t('states.errorBody'),
                        ),
                    })
                  }}
                >
                  <svg viewBox="0 0 24 24" className="size-5" fill="none" stroke="currentColor">
                    <path d="M12 3v9" strokeWidth="2" strokeLinecap="round" />
                    <path d="M6.6 6.6a8 8 0 1 0 10.8 0" strokeWidth="2" strokeLinecap="round" />
                  </svg>
                </HoldButton>
                <p className="text-fg-faint text-[10px] leading-relaxed">
                  {c.t('settings.live.holdHint')}
                </p>
              </div>
            </Card>

            {/* **Paper mode is not offered here, by the client's instruction.**
                The owner chooses between the exchange's demo and live; a third
                thing called "paper" is a simulator the person paying for this
                did not ask to see, and a switch for it next to the live arming
                control invites exactly the wrong question at exactly the wrong
                moment. The adapter stays in the code, with its tests and its
                venue label -- `Onboarding`'s HIDDEN_VENUES keeps it off the
                add-account list for the same reason. What was here was also a
                `useState(true)` bound to nothing: a toggle that moved, changed
                no setting, and told the owner their orders were simulated. */}
            <Card className="p-4">
              <div className="flex items-center justify-between gap-4">
                <div className="min-w-0 flex-1">
                  <Dot
                    tone={killed ? 'short' : 'long'}
                    label={c.t(killed ? 'settings.kill.on' : 'settings.kill.off')}
                  />
                  <p className="text-fg-faint mt-1.5 text-2xs leading-relaxed">
                    {c.t('settings.kill.body')}
                  </p>
                </div>
                <HoldButton
                  label={c.t(killed ? 'dashboard.kill.release' : 'dashboard.kill.stop')}
                  danger={!killed}
                  onComplete={() => {
                    const next = !killed
                    killSwitch.mutate(next, {
                      onSuccess: () =>
                        toast.show({
                          message: c.t(next ? 'dashboard.kill.engaged' : 'dashboard.kill.resumed'),
                          tone: next ? 'error' : 'success',
                        }),
                      onError: (error) =>
                        toast.error(
                          error instanceof ApiError ? error.message : c.t('states.errorBody'),
                        ),
                    })
                  }}
                >
                  {killed ? (
                    <svg viewBox="0 0 24 24" className="size-5" fill="none" stroke="currentColor">
                      <path d="M8 5v14l11-7z" strokeWidth="2" strokeLinejoin="round" />
                    </svg>
                  ) : (
                    <svg viewBox="0 0 24 24" className="size-5" fill="none" stroke="currentColor">
                      <rect x="6" y="6" width="12" height="12" rx="2" strokeWidth="2" />
                    </svg>
                  )}
                </HoldButton>
              </div>
            </Card>
          </div>
        </Section>

        <RoutesSheet open={panel === 'routes'} onClose={() => setPanel(null)} />
        <GatesSheet
          open={panel === 'gates'}
          onClose={() => setPanel(null)}
          profileId={channelGates?.profileId}
          title={channelGates?.title}
          channelId={channelGates?.channelId}
        />
        <ModelsSheet open={panel === 'models'} onClose={() => setPanel(null)} />
        <NotificationsSheet open={panel === 'notifications'} onClose={() => setPanel(null)} />
        <AccountSheet
          account={panel === 'account' ? subject : null}
          onClose={() => setPanel(null)}
          onRotate={() => setPanel('key')}
        />
        <KeySheet account={panel === 'key' ? subject : null} onClose={() => setPanel(null)} />
        <AddAccountSheet open={panel === 'addAccount'} onClose={() => setPanel(null)} />
        <AddChannelSheet open={panel === 'addChannel'} onClose={() => setPanel(null)} />
        <ChannelSheet
          channel={editing}
          onClose={() => setEditing(null)}
          // The channel's own rules open in the same gates sheet the defaults
          // use. Its sheet closes first: two stacked sheets on a phone leaves
          // the owner two "back" gestures from the screen they came from.
          onEditGates={(profileId, title, channelId) => {
            setEditing(null)
            setChannelGates({ profileId, title, channelId })
            setPanel('gates')
          }}
        />
      </Screen>
    </PullToRefresh>
  )
}

// ---------------------------------------------------------------------------

function AccountCard({
  account,
  index,
  onOpen,
  c,
}: {
  account: Account
  index: number
  onOpen: () => void
  c: Copy
}) {
  return (
    <Card index={index} onClick={onOpen} className="p-3.5">
      <div className="mb-2 flex items-center justify-between gap-3">
        <span className="flex min-w-0 items-center gap-2">
          <Dot tone={account.health} />
          <span className="truncate text-sm font-medium">{account.label}</span>
          <Badge tone={ENV_TONE[account.env]}>{c.t(`enums.env.${account.env}`)}</Badge>
        </span>
        <Money value={account.balance} className="shrink-0 text-sm font-semibold" />
      </div>

      {/* Capabilities, probed rather than assumed. "The exchange holds the stop"
          is the difference between a position that survives this process dying
          and one that does not, so it is a badge and not a footnote. */}
      <div className="mb-2 flex flex-wrap gap-1.5">
        <Badge tone={account.nativeStops ? 'long' : 'short'}>
          {c.t(
            account.nativeStops ? 'settings.account.stopsOnVenue' : 'settings.account.stopsInBot',
          )}
        </Badge>
        {/* Position mode stays: it is a fact about the venue account, the
            adapter reads it from the venue at startup, and an order shaped for
            the wrong one is rejected outright.

            Margin mode and leverage are gone. They are columns on the account
            row that the trade path never reads -- the executor applies the
            *risk profile's* margin mode and the *planner's* leverage, which is
            ADR-010's rule that the planner is the only sizing path. Shown here
            they were two numbers that looked like settings, could be edited,
            and governed nothing; the ones that govern are in the gates sheet. */}
        <Badge tone="neutral">{c.t(`enums.position.${account.position}`)}</Badge>
      </div>

      <div className="text-fg-faint flex items-center gap-2 text-2xs">
        <span>
          {account.venue === 'BingX'
            ? account.venue
            : c.t(account.venue === 'paper' ? 'enums.venue.paper' : 'enums.venue.mt5')}
        </span>
        {account.fingerprint && (
          <>
            <span>·</span>
            <span className="tnum" dir="ltr">
              {account.fingerprint}
            </span>
          </>
        )}
        {account.venue !== 'mt5' && account.version > 0 && (
          <>
            <span>·</span>
            <span>{c.tn('settings.account.keyVersionShort', account.version)}</span>
          </>
        )}
      </div>
    </Card>
  )
}

/** The rail, the knob, and the gap the knob keeps from both ends. */
const TRACK = 48
const KNOB = 20
const INSET = 4
const TRAVEL = TRACK - KNOB - INSET * 2

/**
 * A switch, anchored.
 *
 * The knob was `absolute top-1` with **no horizontal anchor**, and an animated
 * `x` on top of that. An absolutely positioned box with `left: auto` and
 * `right: auto` lands on its *static position* -- wherever it would have sat in
 * flow -- and the translate is then measured from a place nobody chose. Under
 * Persian it happened to land right; under English the knob sat half outside its
 * own pill, which is what the client saw.
 *
 * This is the third instance in this app of one rule: **anchor physically, and
 * travel physically.** `left-0` is a real edge. The offset is a real distance
 * from it. Direction then decides only which end means *on* -- left in Persian,
 * right in English, the way every native switch mirrors.
 *
 * The travel is a **CSS transition, not an animated prop**, and that is now the
 * settled answer in this codebase for a slide between two known points: the
 * segmented indicator and the bottom sheet arrived at it before this did. A
 * declared transform is correct in the first painted frame whether or not any
 * animation ever runs -- which matters for a control whose position *is* its
 * value. An animation that has not started yet must never be able to say "off"
 * about a switch that is on.
 */
function Toggle({ on, onChange }: { on: boolean; onChange: (value: boolean) => void }) {
  const { lang } = useCopy()
  const atFarEnd = on !== (lang === 'fa')

  return (
    <motion.button
      type="button"
      role="switch"
      aria-checked={on}
      onClick={() => {
        haptic.select()
        onChange(!on)
      }}
      whileTap={{ scale: 0.94, transition: { duration: 0 } }}
      transition={respectMotion(spring.snappy)}
      className={cn(
        'relative h-7 w-12 shrink-0 rounded-full transition-colors duration-200',
        on ? 'bg-accent' : 'bg-surface-3',
      )}
    >
      <span
        className={cn(
          'absolute top-1 left-0 size-5 rounded-full bg-white shadow-sm',
          'motion-safe:transition-transform motion-safe:duration-[260ms]',
          // Overshoots a little and settles back, which is what makes a switch
          // feel thrown rather than moved.
          'motion-safe:ease-[cubic-bezier(0.34,1.56,0.64,1)]',
        )}
        style={{ transform: `translateX(${atFarEnd ? INSET + TRAVEL : INSET}px)` }}
      />
    </motion.button>
  )
}

// ---------------------------------------------------------------------------

/**
 * "What happens if a signal arrives right now."
 *
 * The resolved route with the provenance of every value: which came from the
 * channel and which was inherited from the general settings. A settings screen
 * that shows stored columns cannot answer this, because the answer is the whole
 * chain applied -- and a surprise is only explainable if the chain is visible.
 */
function RoutesSheet({ open, onClose }: { open: boolean; onClose: () => void }) {
  const c = useCopy()
  const { data: channelRows } = useChannels()
  const { data: routeRows } = useRoutes()
  const { data: accountRows } = useAccounts()
  const { data: defaultsRow } = useDefaults()
  const CHANNELS = useMemo(
    () => adaptChannels(channelRows, routeRows, accountRows, defaultsRow),
    [channelRows, routeRows, accountRows, defaultsRow],
  )
  return (
    <Sheet open={open} onClose={onClose} title={c.t('settings.routes.title')}>
      <div className="space-y-3">
        <p className="text-fg-dim text-xs leading-relaxed">
          <Trans i18nKey="settings.routes.intro" components={{ i: <em /> }} />
        </p>

        {CHANNELS.map((channel, index) => (
          <motion.div
            key={channel.id}
            initial={prefersReducedMotion() ? false : { opacity: 0, y: 6 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ ...spring.standard, delay: stagger(index) }}
          >
            <Card className="p-3.5">
              <div className="mb-2.5 flex items-center justify-between gap-2">
                <span className="truncate text-sm font-medium">{channel.title}</span>
                <Badge tone={channel.mode === 'trading' ? 'long' : 'neutral'}>
                  {c.t(`enums.channelMode.${channel.mode}`)}
                </Badge>
              </div>

              <div className="flex flex-wrap items-center gap-1.5 text-2xs">
                <span className="bg-surface-2 rounded-sm px-2 py-1">{channel.title}</span>
                <span className="text-accent">←</span>
                <span className="bg-surface-2 rounded-sm px-2 py-1">
                  {c.t(
                    channel.mode === 'trading'
                      ? 'settings.routes.tradingAccount'
                      : 'settings.routes.monitoringAccount',
                  )}
                </span>
                <span className="text-accent">←</span>
                <span className="bg-accent-wash text-accent rounded-sm px-2 py-1 font-medium">
                  {/* An empty chip read as "this route goes to (nothing)" with no
                      word for it. Say so when it is true. */}
                  {channel.account || c.t('settings.routes.noAccount')}
                </span>
                <Badge tone="neutral">{c.t(`enums.source.${channel.source}`)}</Badge>
              </div>
            </Card>
          </motion.div>
        ))}

        <div className="bg-surface-2 rounded-md px-3 py-2.5">
          <p className="text-fg-dim text-2xs leading-relaxed">{c.t('settings.routes.note')}</p>
        </div>
      </div>
    </Sheet>
  )
}

function GatesSheet({
  open,
  onClose,
  profileId,
  title,
  channelId,
}: {
  open: boolean
  onClose: () => void
  /**
   * Which profile to edit. Omitted means the owner's defaults.
   *
   * A channel given its own settings gets a cloned profile, and it is edited
   * with this same sheet -- the rules are the same rules, and a second screen
   * for them would be a second place for them to drift.
   */
  profileId?: number
  title?: string
  /**
   * Whose routing this sheet edits.
   *
   * Omitted means the owner's defaults -- what a newly added channel inherits.
   * Given, it is that channel's own mode and account, which is what "separate
   * settings" means for a channel: its own gates *and* its own destination.
   */
  channelId?: number
}) {
  const c = useCopy()
  const toast = useToast()
  const { data: profiles, isLoading } = useRiskProfiles()
  const { data: catalogue } = useEnums()
  const { data: templateList } = useRiskTemplates()
  const { data: accountRows } = useAccounts()
  const save = useUpdateRiskProfile()
  const routing = useRoutingTarget(channelId)
  const venue: GateVenue = useMemo(() => {
    const account = accountRows?.find((row) => row.account_id === routing.accountId)
    return account?.exchange === 'mt5' ? 'mt5' : 'crypto'
  }, [accountRows, routing.accountId])
  // The two sets are not interchangeable: a three-rung ladder and 25x are a
  // crypto posture, and applying them to a broker account would set a ladder
  // the terminal cannot hold and a leverage the account may not offer.
  const templates = useMemo(
    () =>
      (templateList?.templates ?? []).filter((row) =>
        venue === 'mt5' ? row.venue === 'mt5' : row.venue !== 'mt5',
      ),
    [templateList, venue],
  )

  const profile = profileId
    ? profiles?.find((row) => row.profile_id === profileId)
    : (profiles?.find((row) => row.is_default) ?? profiles?.[0])

  // Only what the owner has touched. Everything else is read straight off the
  // profile, so a value changed elsewhere shows up on the next refetch instead
  // of being pinned to whatever this component saw first.
  const [edited, setEdited] = useState<Record<string, GateValue>>({})
  const set = (key: string, value: GateValue) =>
    setEdited((current) => {
      const next = { ...current, [key]: value }
      // Changing the risk mode changes what the number under it *is*, and with
      // it the range that number may take. Half a percent is an ordinary risk
      // setting; half a USDT is not a budget anybody meant to type -- and the
      // stepper's own minimum already says so, so leaving it there would show a
      // value the control calls impossible. Clamped visibly, at the moment the
      // mode changes, rather than silently at save.
      if (key === 'riskMode' && profile) {
        const shape = riskValueShape(String(value), venue)
        const current_ = Number(next.riskPerTrade ?? profile.risk_value)
        const clamped = Math.min(Math.max(current_, shape.min ?? 0), shape.max ?? current_)
        if (clamped !== current_) next.riskPerTrade = clamped
      }
      return next
    })

  const rows = gatesFrom(profile, edited, venue)
  // The ladder, reported up by `TargetShares`. `null` means nothing sendable --
  // unchanged, or mid-drag and not summing to 100.
  const [ladder, setLadder] = useState<number[] | null>(null)

  // The trailing choice, reported up by `TrailingRules` the same way.
  const [trail, setTrail] = useState<TrailPatch | null>(null)

  // The parallel switch, drafted like the gates above it. Wrapped in an object
  // because `null` is one of its real values ("inherit") and the untouched
  // state has to be distinguishable from "set back to inherit".
  const [parallelDraft, setParallelDraft] = useState<{ value: boolean | null } | null>(null)
  const parallelSaved = routing.parallel.saved
  const parallelValue = parallelDraft !== null ? parallelDraft.value : parallelSaved
  const parallelDirty = parallelDraft !== null && parallelDraft.value !== parallelSaved

  // Closing means discard. This component stays mounted while its sheet is
  // hidden, so leaving these drafts in state would carry a default profile's
  // unsaved edit into a channel override (or the other way round) the next
  // time the same sheet opens.
  const discard = () => {
    setEdited({})
    setLadder(null)
    setTrail(null)
    setParallelDraft(null)
    onClose()
  }

  const changed =
    (profile ? hasChanges(profile, edited) : false) ||
    ladder !== null ||
    trail !== null ||
    parallelDirty

  const commit = () => {
    if (!profile) return
    const patch = {
      ...patchFor(profile, edited),
      ...(ladder ? { tp_shares: ladder.map(String) } : {}),
      ...(trail ?? {}),
    }
    const profileDirty = Object.keys(patch).length > 0
    const parallelNext = parallelDirty ? parallelDraft!.value : undefined
    const finish = () => {
      // The toast waits on the server. The previous version fired it on the
      // click, so a save that never happened still said it had.
      toast.success(c.t('settings.gates.saved'))
      discard()
    }
    const fail = (error: unknown) => {
      // The server writes this sentence, in the reader's language, and it
      // says which rule was refused. Paraphrasing it here would lose that.
      toast.error(error instanceof ApiError ? error.message : c.t('states.errorBody'))
    }
    if (!profileDirty) {
      if (parallelNext !== undefined)
        routing.parallel.save(parallelNext, { onSuccess: finish, onError: fail })
      return
    }
    save.mutate(
      { profileId: profile.profile_id, patch },
      {
        onSuccess: () => {
          if (parallelNext !== undefined) {
            routing.parallel.save(parallelNext, { onSuccess: finish, onError: fail })
          } else {
            finish()
          }
        },
        onError: fail,
      },
    )
  }

  return (
    <Sheet
      open={open}
      onClose={discard}
      title={title ?? c.t('settings.gates.title')}
      footer={
        <Button block variant="primary" disabled={!changed || save.isPending} onClick={commit}>
          {save.isPending ? c.t('common.saving') : c.t('common.save')}
        </Button>
      }
    >
      <div className="space-y-4">
        <p className="text-fg-dim text-xs leading-relaxed">{c.t('settings.gates.intro')}</p>

        {venue === 'mt5' && (
          <p className="bg-surface-2 text-fg-dim rounded-md px-3 py-2.5 text-2xs leading-relaxed">
            {c.t('settings.gates.venue.mt5')}
          </p>
        )}

        {profile && templates.length > 0 && (
          <div>
            <p className="text-fg-faint mb-2 text-2xs">{c.t('settings.gates.templates.title')}</p>
            <div className="grid grid-cols-2 gap-2">
              {templates.map((template) => (
                <button
                  key={template.code}
                  type="button"
                  onClick={() => {
                    haptic.select()
                    setEdited(editsFromTemplate(template.gates))
                    // Said out loud because nothing was written. The form has
                    // changed under the owner's thumb and Save has come alive;
                    // leaving them to infer that a tap did something is how a
                    // control gets tapped twice.
                    //
                    // Neutral, not success: `success` fires the gain haptic,
                    // and this is the one tap on this screen that deliberately
                    // saves nothing.
                    toast.show({
                      message: c.t('settings.gates.templates.applied'),
                      tone: 'neutral',
                    })
                  }}
                  className="bg-surface-2 border-line hover:border-accent active:bg-surface-3 min-h-12 cursor-pointer rounded-md border px-3 py-2.5 text-start transition-colors"
                >
                  <span className="text-fg block text-xs font-medium">
                    {c.lang === 'en' ? template.en : template.fa}
                  </span>
                  <span className="text-fg-faint mt-1 block text-[10px] leading-relaxed">
                    {c.lang === 'en' ? template.en_note : template.fa_note}
                  </span>
                </button>
              ))}
            </div>
            {/* The sentence that keeps this from reading as a two-way switch --
                which is exactly what the two profile rows it replaced looked
                like, and were not. */}
            <p className="text-fg-faint mt-2 text-[10px] leading-relaxed">
              {c.t('settings.gates.templates.note')}
            </p>
          </div>
        )}

        {isLoading || !profile ? (
          // No rows rather than eleven plausible defaults. A screen that shows
          // settings nobody set is how the old version misled.
          <p className="text-fg-faint text-2xs">{c.t('settings.gates.loading')}</p>
        ) : (
          <div className="space-y-1.5">
            {rows.map(({ spec, value: stored }) => {
              const value = edited[spec.key] ?? stored
              const options = catalogue?.enums[spec.table ?? ''] ?? []

              return (
                // `data-gate` is for the tests, and it earns its place: a
                // gate row was previously located by counting steppers, so
                // adding one moved the target and the assertion silently
                // changed which rule it was about.
                <div
                  key={spec.key}
                  data-gate={spec.key}
                  className="bg-surface-2 rounded-md px-3 py-2.5"
                >
                  <div className="mb-2 flex items-baseline justify-between gap-3">
                    <span className="min-w-0 text-sm">
                      {c.t(`settings.gates.${spec.key}.label`)}
                    </span>
                    {spec.kind === 'number' && (
                      <span className="text-fg-faint shrink-0 text-[10px]">
                        {c.t('settings.gates.range', {
                          min: c.n(spec.min ?? 0),
                          max: c.n(spec.max ?? 0),
                        })}
                      </span>
                    )}
                  </div>

                  {spec.kind === 'duration' ? (
                    <div className="scroll-x -mx-1 px-1">
                      <ChipGroup
                        value={String(value)}
                        onChange={(next) => set(spec.key, Number(next))}
                        options={durationOptions(spec.options ?? [], Number(value)).map(
                          (minutes) => ({
                            value: String(minutes),
                            label: duration(c, minutes),
                          }),
                        )}
                      />
                    </div>
                  ) : spec.kind === 'number' ? (
                    <Stepper
                      value={Number(value)}
                      onChange={(next) => set(spec.key, next)}
                      min={spec.min ?? 0}
                      max={spec.max ?? 0}
                      step={spec.step ?? 1}
                      format={(raw) =>
                        spec.nullable && raw === 0
                          ? c.t('settings.gates.noLimit')
                          : c.t(spec.valueKey ?? `settings.gates.${spec.key}.value`, {
                              // Rounded before formatting: tenth-of-a-percent
                              // steps accumulate binary error, and
                              // `0.30000000000000004%` is not a risk setting.
                              n: c.n(Number(raw.toFixed(2))),
                              count: Math.round(raw),
                            })
                      }
                      labels={{
                        decrease: c.t('settings.gates.decrease'),
                        increase: c.t('settings.gates.increase'),
                      }}
                    />
                  ) : (
                    <div className="scroll-x -mx-1 px-1">
                      <ChipGroup
                        value={String(value)}
                        onChange={(next) => set(spec.key, next)}
                        // The words are the server's. This client holds no copy
                        // of the risk vocabulary at all.
                        options={options.map((option) => ({
                          value: option.value,
                          label: c.lang === 'en' ? option.en : option.fa,
                        }))}
                      />
                    </div>
                  )}

                  {/* Every rule says what it does, unconditionally. A setting
                      whose effect the owner has to guess at is one they will
                      either leave alone or set wrongly, and both of those are
                      decisions about how their money is traded. */}
                  <p className="text-fg-faint mt-2 text-[10px] leading-relaxed">
                    {c.t(`settings.gates.${spec.key}.hint`)}
                  </p>
                </div>
              )
            })}
          </div>
        )}

        {/* Where the trades go, at the end of the rules that decide whether
            there are any.

            **In here rather than in a section of its own**, because that is
            what it is: mode and account are part of the same answer as the
            eleven gates above -- "what happens when a signal arrives" -- and
            splitting them put half the answer on a different screen. On the
            defaults this sets what a newly added channel inherits; opened from
            a channel with its own settings, it sets that channel's. */}
        <div className="border-line space-y-2 border-t pt-4">
          <p className="text-fg text-xs font-medium">{c.t('settings.routing.title')}</p>
          <p className="text-fg-faint text-[10px] leading-relaxed">{c.t(routing.hint)}</p>
          <ModeAndAccount
            mode={routing.mode}
            accountId={routing.accountId}
            accounts={accountRows}
            onModeChange={routing.setMode}
            onAccountChange={routing.setAccount}
          />
          {/* Whether a similar signal may hold a second position. A switch
              that only ever said on/off would be lying on the channel side --
              most channels never touch it, and "inherited" is the state they
              are actually in -- so the channel gets the third chip and the
              resolved value is said beside it. */}
          <div className="space-y-1.5">
            <p className="text-fg-dim text-xs">{c.t('settings.parallel.title')}</p>
            <p className="text-fg-faint text-[10px] leading-relaxed">
              {c.t(channelId ? 'settings.parallel.channelHint' : 'settings.parallel.hint')}
            </p>
            <ChipGroup
              value={parallelValue === null ? 'inherit' : parallelValue ? 'on' : 'off'}
              onChange={(next: string) => {
                haptic.select()
                setParallelDraft({ value: next === 'inherit' ? null : next === 'on' })
              }}
              options={
                channelId
                  ? [
                      { value: 'inherit', label: c.t('settings.parallel.inherit') },
                      { value: 'on', label: c.t('settings.parallel.on') },
                      { value: 'off', label: c.t('settings.parallel.off') },
                    ]
                  : [
                      { value: 'on', label: c.t('settings.parallel.on') },
                      { value: 'off', label: c.t('settings.parallel.off') },
                    ]
              }
            />
            {channelId && (
              <p className="text-fg-faint text-[10px]">
                {c.t(
                  parallelValue === null
                    ? routing.parallel.effective
                      ? 'settings.parallel.onInherited'
                      : 'settings.parallel.offInherited'
                    : parallelValue
                      ? 'settings.parallel.on'
                      : 'settings.parallel.off',
                )}
              </p>
            )}
          </div>
        </div>

        {/* And the ladder, on the same profile as the rules above it. It had a
            sheet of its own reached from a row on the settings screen, which
            meant a channel given "its own settings" got its own eleven gates
            and went on sharing everybody else's ladder. */}
        {venue !== 'mt5' && <TargetShares open={open} profileId={profileId} onChange={setLadder} />}

        {profile && (
          <TrailingRules
            open={open}
            profile={profile}
            targets={venue === 'mt5' ? 1 : (ladder?.length ?? profile.tp_count)}
            onChange={setTrail}
          />
        )}

        <div className="bg-surface-2 rounded-md px-3 py-2.5">
          <p className="text-fg-dim text-2xs leading-relaxed">
            <Trans i18nKey="settings.gates.note" components={{ b: <strong /> }} />
          </p>
        </div>
      </div>
    </Sheet>
  )
}

/**
 * Mode and account for whichever thing the gates sheet is editing.
 *
 * Two shapes behind one control. The owner's defaults keep theirs in
 * `owner_defaults`; a channel keeps its own on the channel row and falls back
 * to the defaults for anything it has not overridden. The sheet should not have
 * to know which it is looking at, so the difference is resolved here and it
 * hands back one mode, one account, and two setters.
 *
 * The fallback matters on the channel side: showing an empty account for a
 * channel that has not overridden one would say "nothing is chosen" when the
 * default is what is actually in force.
 */
function useRoutingTarget(channelId?: number): {
  mode: Mode
  accountId: number | null
  hint: string
  setMode: (next: Mode) => void
  setAccount: (next: number) => void
  parallel: {
    /** What the target itself says; `null` on a channel means "inherit". */
    saved: boolean | null
    /** What actually applies once the default underneath is resolved in. */
    effective: boolean
    /**
     * Persist on demand. The switch is one of the rules behind the sheet's
     * Save button, not a save-on-tap control: the sheet keeps the draft and
     * calls this from `commit`, like every other gate.
     */
    save: (
      value: boolean | null,
      opts?: { onSuccess?: () => void; onError?: (error: unknown) => void },
    ) => void
  }
} {
  const { data: defaults } = useDefaults()
  const { data: channels } = useChannels()
  const saveDefaults = useUpdateDefaults()
  const updateChannel = useUpdateChannel()

  const channel = channelId ? channels?.find((row) => row.channel_id === channelId) : undefined

  if (channel) {
    const chosen = channel.mode ?? channel.effective_mode
    const mode: Mode = chosen === 'trading' ? 'trading' : 'monitoring'
    return {
      mode,
      accountId:
        mode === 'trading'
          ? (channel.trading_account_id ?? defaults?.trading_account_id ?? null)
          : (channel.monitoring_account_id ?? defaults?.monitoring_account_id ?? null),
      hint: 'settings.routing.channelHint',
      setMode: (next) =>
        updateChannel.mutate({ channelId: channel.channel_id, patch: { mode: next } }),
      setAccount: (next) =>
        updateChannel.mutate({
          channelId: channel.channel_id,
          patch:
            mode === 'trading' ? { trading_account_id: next } : { monitoring_account_id: next },
        }),
      parallel: {
        saved: channel.allow_parallel_same_symbol,
        effective: channel.effective_allow_parallel_same_symbol,
        save: (value, opts) =>
          updateChannel.mutate(
            { channelId: channel.channel_id, patch: { allow_parallel_same_symbol: value } },
            opts,
          ),
      },
    }
  }

  const mode: Mode = defaults?.default_channel_mode === 'trading' ? 'trading' : 'monitoring'
  return {
    mode,
    accountId:
      mode === 'trading'
        ? (defaults?.trading_account_id ?? null)
        : (defaults?.monitoring_account_id ?? null),
    hint: 'settings.routing.defaultsHint',
    setMode: (next) => saveDefaults.mutate({ default_channel_mode: next }),
    setAccount: (next) =>
      saveDefaults.mutate(
        mode === 'trading' ? { trading_account_id: next } : { monitoring_account_id: next },
      ),
    parallel: {
      // The owner's defaults hold a plain boolean; a channel holds the same
      // switch with a third state -- `null`, "follow the default" -- which is
      // what "inherit" means everywhere else on this sheet.
      saved: defaults?.allow_parallel_same_symbol ?? false,
      effective: defaults?.allow_parallel_same_symbol ?? false,
      save: (value, opts) =>
        // The defaults switch has no "inherit" state, so `value` is a real
        // boolean here whatever the shared signature admits.
        saveDefaults.mutate({ allow_parallel_same_symbol: value ?? false }, opts),
    },
  }
}

/**
 * Which notifications arrive.
 *
 * **The switches used to be a `useState` and nothing else.** Turning one off
 * changed a boolean in a component; the notification still arrived, and the
 * switch still looked off the next time the sheet opened.
 *
 * **Only the kinds the server says are silenceable get a row.** The old list
 * offered to switch off "position unprotected" and the kill switch -- the two
 * alerts that say money is at risk right now. A toggle the server ignores is
 * worse than a missing one, because the owner believes they turned something
 * off and stops looking for it.
 *
 * Saved on each change rather than behind a Save button: one switch is one
 * decision, and a page of switches with a Save button is a page somebody
 * closes without pressing it.
 */
function NotificationsSheet({ open, onClose }: { open: boolean; onClose: () => void }) {
  const c = useCopy()
  const toast = useToast()
  const { data: prefs, isLoading } = useNotificationPrefs()
  const { data: catalogue } = useEnums()
  const save = useSetNotificationPrefs()

  const muted = new Set(prefs?.muted ?? [])

  const toggle = (kind: string, on: boolean) => {
    const next = new Set(muted)
    if (on) next.delete(kind)
    else next.add(kind)
    save.mutate([...next], {
      onError: (error) => {
        toast.error(error instanceof ApiError ? error.message : c.t('states.errorBody'))
      },
    })
  }

  return (
    <Sheet open={open} onClose={onClose} title={c.t('settings.notifications.title')}>
      <div className="space-y-4">
        <p className="text-fg-dim text-xs leading-relaxed">{c.t('settings.notifications.note')}</p>
        {isLoading || !prefs ? (
          <p className="text-fg-faint text-2xs">{c.t('settings.notifications.loading')}</p>
        ) : (
          <>
            <Card>
              {prefs.silenceable.map((kind) => {
                const label = catalogue?.enums.notification_kind?.find((e) => e.value === kind)
                return (
                  <Row
                    key={kind}
                    label={
                      <span className="flex items-center gap-2.5">
                        {/* The glyph is the server's too -- it is what the owner
                            reads in a notification shade before deciding to open
                            it, so the two must not drift. */}
                        <span aria-hidden>{label?.icon ?? '🔔'}</span>
                        <span>{(c.lang === 'en' ? label?.en : label?.fa) ?? kind}</span>
                      </span>
                    }
                    value={<Toggle on={!muted.has(kind)} onChange={(on) => toggle(kind, on)} />}
                  />
                )
              })}
            </Card>
            {/* Why some alerts have no switch. Without this the list reads as
                incomplete rather than as deliberate. */}
            <p className="text-fg-faint text-2xs leading-relaxed">
              {c.t('settings.notifications.always')}
            </p>
          </>
        )}
      </div>
    </Sheet>
  )
}

/**
 * One account, in full -- and the two things a venue can differ on.
 *
 * `ExchangeCode`, the adapter registry and the capability probe already treat a
 * venue as data rather than a branch, so this screen shows what was *probed*
 * rather than what BingX happens to do. The day a second venue exists, nothing
 * here changes.
 */
function AccountSheet({
  account,
  onClose,
  onRotate,
}: {
  account: Account | null
  onClose: () => void
  onRotate: () => void
}) {
  const toast = useToast()
  const c = useCopy()
  const test = useTestAccount()
  const remove = useDeleteAccount()
  const [confirmDelete, setConfirmDelete] = useState(false)
  useEffect(() => setConfirmDelete(false), [account?.id])

  return (
    <Sheet open={Boolean(account)} onClose={onClose} title={account?.label}>
      {account && (
        <div className="space-y-4">
          <div className="flex items-center justify-between">
            <span className="flex items-center gap-2">
              <Badge tone={ENV_TONE[account.env]}>{c.t(`enums.env.${account.env}`)}</Badge>
              <Badge tone="neutral">
                {account.venue === 'BingX'
                  ? account.venue
                  : c.t(account.venue === 'paper' ? 'enums.venue.paper' : 'enums.venue.mt5')}
              </Badge>
            </span>
            <Money value={account.balance} className="text-md font-semibold" />
          </div>

          {account.env === 'live' && account.balance === 0 && (
            <div className="bg-warn/10 border-warn/25 rounded-md border px-3 py-2.5">
              <p className="text-warn text-xs leading-relaxed">
                {c.t('settings.account.zeroBalance')}
              </p>
            </div>
          )}

          <Card>
            <Row
              label={c.t('settings.account.leverage')}
              value={<Num value={account.leverage} suffix="x" still />}
            />
            <Row
              label={c.t('settings.account.marginMode')}
              value={c.t(`enums.margin.${account.margin}`)}
            />
            <Row
              label={c.t('settings.account.positionMode')}
              value={c.t(
                account.position === 'hedge' ? 'enums.position.hedgeLong' : 'enums.position.oneway',
              )}
              hint={c.t('settings.account.positionModeHint')}
            />
            <Row
              label={c.t('settings.account.stop')}
              value={c.t(
                account.nativeStops ? 'settings.account.stopOnVenue' : 'settings.account.stopInBot',
              )}
              hint={
                account.nativeStops
                  ? c.t('settings.account.stopHintVenue')
                  : c.t('settings.account.stopHintBot')
              }
            />
            <Row
              label={c.t(
                account.venue === 'mt5' ? 'settings.account.bridge' : 'settings.account.websocket',
              )}
              value={c.t(
                account.online ? 'settings.account.connected' : 'settings.account.disconnected',
              )}
              hint={account.venue === 'mt5' ? c.t('settings.account.bridgeHint') : undefined}
            />
          </Card>

          {account.venue === 'mt5' ? (
            <Card>
              <Row
                label={c.t('settings.account.mt5Password')}
                value={c.t('settings.account.mt5PasswordValue')}
                hint={c.tn('settings.account.mt5PasswordHint', account.version)}
              />
            </Card>
          ) : account.version > 0 ? (
            <Card>
              <Row
                label={c.t('settings.account.fingerprint')}
                value={
                  <span className="tnum" dir="ltr">
                    {account.fingerprint}
                  </span>
                }
                hint={c.tn('settings.account.fingerprintHint', account.version)}
              />
            </Card>
          ) : null}

          <div className="flex gap-2">
            {/* Asks the venue. It used to wait 1.2 seconds and say yes -- for a
                revoked key, a blocked IP, a clock outside the signing window,
                anything. The endpoint writes its answer onto the account row,
                so the health the dashboard shows and the health this reports
                cannot disagree.

                Not for MT5: there is no API key to test. The hosted terminal's
                heartbeat already drives the bridge row above and the account's
                health, so a second button would offer a check the app cannot
                perform any better. */}
            {account.venue !== 'mt5' && (
              <Button
                block
                variant="secondary"
                loading={test.isPending}
                onClick={() =>
                  test.mutate(account.id, {
                    onSuccess: (verdict) =>
                      verdict.ok
                        ? toast.success(
                            verdict.balance_usd
                              ? c.t('settings.account.testOkWithBalance', {
                                  balance: verdict.balance_usd,
                                })
                              : c.t('settings.account.testOk'),
                          )
                        : // The venue's own sentence, not ours.
                          toast.error(verdict.detail || c.t('states.errorBody')),
                    onError: (error) =>
                      toast.error(
                        error instanceof ApiError ? error.message : c.t('states.errorBody'),
                      ),
                  })
                }
              >
                {c.t('settings.account.test')}
              </Button>
            )}
            {account.venue !== 'mt5' && account.version > 0 && (
              <Button block variant="secondary" onClick={onRotate}>
                {c.t('settings.account.rotate')}
              </Button>
            )}
            {confirmDelete ? (
              <>
                <p className="text-warn text-2xs leading-relaxed">
                  {c.t('settings.account.deleteWarning')}
                </p>
                <Button
                  block
                  variant="destructive"
                  disabled={remove.isPending}
                  onClick={() =>
                    remove.mutate(account.id, {
                      onSuccess: () => {
                        toast.success(c.t('settings.account.deleted'))
                        onClose()
                      },
                      onError: (error) => {
                        const reason = error instanceof ApiError ? error.detail?.reason : undefined
                        toast.error(
                          reason === 'account_has_trades'
                            ? c.t('settings.account.deleteBlocked')
                            : error instanceof ApiError
                              ? error.message
                              : c.t('states.errorBody'),
                        )
                      },
                    })
                  }
                >
                  {c.t('settings.account.deleteConfirm')}
                </Button>
                <Button block variant="ghost" onClick={() => setConfirmDelete(false)}>
                  {c.t('common.cancel')}
                </Button>
              </>
            ) : (
              <Button block variant="destructive" onClick={() => setConfirmDelete(true)}>
                {c.t('settings.account.delete')}
              </Button>
            )}
          </div>
        </div>
      )}
    </Sheet>
  )
}

/**
 * Replacing an API key -- a first-class action, not a script.
 *
 * The client rotates keys themselves and will do it more than once, and a
 * rotation that needs SSH is a rotation that gets postponed, which is how a
 * leaked key stays live.
 *
 * The order is the safety property and it is shown as three steps rather than
 * described in a sentence: the server verifies the new credential with a
 * read-only balance call **before** storing anything, then re-encrypts, then
 * bumps the key version -- which is part of the encryption AAD, so old ciphertext
 * cannot be replayed under the new key. The old key keeps working the whole time,
 * so a typo cannot take trading offline.
 */
function KeySheet({ account, onClose }: { account: Account | null; onClose: () => void }) {
  const c = useCopy()
  const toast = useToast()
  const replace = useReplaceCredentials()
  const [apiKey, setApiKey] = useState('')
  const [apiSecret, setApiSecret] = useState('')

  const steps = [c.t('settings.key.step1'), c.t('settings.key.step2'), c.t('settings.key.step3')]

  /**
   * Rotate the key. On the server, which it did not used to do.
   *
   * This was `setStage(1)` and three `setTimeout`s: it walked the three steps,
   * ticked them green, toasted "done" and **made no request**. The two inputs
   * above were uncontrolled -- no `value`, no `onChange` -- so what the owner
   * typed was read by nothing at all. An owner rotating a leaked key would have
   * been told it was rotated while the leaked key kept trading.
   *
   * The steps are still shown, because the *order* is the safety property and
   * it is worth seeing: the server proves the new credential against the venue
   * before storing anything, so a typo costs a refusal rather than an outage.
   * They are now driven by the request rather than by a timer.
   */
  const submit = () => {
    if (!account) return
    replace.mutate(
      { accountId: account.id, apiKey: apiKey.trim(), apiSecret: apiSecret.trim() },
      {
        onSuccess: (verdict) => {
          haptic.confirm()
          toast.success(
            verdict.balance_usd
              ? c.t('settings.key.doneWithBalance', { balance: verdict.balance_usd })
              : c.t('settings.key.done'),
          )
          setApiKey('')
          setApiSecret('')
          onClose()
        },
        // The venue's own words. "Incorrect apiKey" and "IP not allowed" send
        // the owner to completely different places.
        onError: (error) =>
          toast.error(error instanceof ApiError ? error.message : c.t('states.errorBody')),
      },
    )
  }

  const stage = replace.isPending ? 2 : 0

  return (
    <Sheet
      open={Boolean(account)}
      onClose={() => {
        setApiKey('')
        setApiSecret('')
        onClose()
      }}
      title={c.t('settings.key.title')}
      footer={
        <Button
          block
          variant="primary"
          loading={replace.isPending}
          disabled={apiKey.trim().length < 8 || apiSecret.trim().length < 8}
          onClick={submit}
        >
          {c.t(replace.isPending ? 'settings.key.submitting' : 'settings.key.submit')}
        </Button>
      }
    >
      <div className="space-y-4">
        <p className="text-fg-dim text-xs leading-relaxed">{c.t('settings.key.intro')}</p>

        {/* Controlled, which they were not. An uncontrolled password field in a
            rotation form is a field whose contents nothing can ever read. */}
        <label className="block">
          <span className="text-fg-dim mb-1.5 block text-2xs">API Key</span>
          <input
            type="password"
            autoComplete="off"
            spellCheck={false}
            dir="ltr"
            placeholder="••••••••••••••••"
            value={apiKey}
            onChange={(event) => setApiKey(event.target.value)}
            className="bg-surface-2 border-line h-12 w-full rounded-md border px-3 text-sm"
          />
        </label>

        <label className="block">
          <span className="text-fg-dim mb-1.5 block text-2xs">API Secret</span>
          <input
            type="password"
            autoComplete="off"
            spellCheck={false}
            dir="ltr"
            placeholder="••••••••••••••••"
            value={apiSecret}
            onChange={(event) => setApiSecret(event.target.value)}
            className="bg-surface-2 border-line h-12 w-full rounded-md border px-3 text-sm"
          />
        </label>

        {/* The order matters more than the fields do, so it is shown. */}
        <div className="bg-surface-2 rounded-md px-3.5 py-3">
          {steps.map((step, index) => {
            const done = stage > index + 1
            const active = stage === index + 1
            return (
              <div key={step} className="flex items-center gap-2.5 py-1">
                <span
                  className={cn(
                    'grid size-4 shrink-0 place-items-center rounded-full text-[9px]',
                    done
                      ? 'bg-long text-white'
                      : active
                        ? 'bg-accent text-white'
                        : 'bg-surface-3 text-fg-faint',
                  )}
                >
                  {done ? '✓' : c.n(index + 1)}
                </span>
                <span className={cn('text-2xs', done || active ? 'text-fg' : 'text-fg-faint')}>
                  {step}
                </span>
              </div>
            )
          })}
        </div>

        <div className="bg-surface-2 rounded-md px-3 py-2.5">
          <p className="text-fg-faint text-2xs leading-relaxed">
            <Trans i18nKey="settings.key.note" components={{ i: <em /> }} />
          </p>
        </div>
      </div>
    </Sheet>
  )
}

/**
 * How a position is split across its targets -- the whole ladder, exactly.
 *
 * **The old control could not say what the owner meant.** Three fixed sliders,
 * each move rebalancing every other leg proportionally. A four-target signal had
 * no representation at all, and no single share could be set to a chosen number,
 * because reaching for 30 on the second slid the third out from under it. The
 * client's word was "بهینه نیست", and they were right: this is the setting that
 * decides where a winning trade's money actually comes out.
 *
 * **Three things make it exact.**
 *
 * *The count is chosen.* Two to six rungs, added and removed here, because
 * channels post ladders of different lengths and the profile has to be able to
 * describe them.
 *
 * *Locks.* A decided share is pinned and redistribution steps around it. This is
 * how an allocation is actually filled in -- one leg at a time, each staying put
 * once it is right.
 *
 * *The slider knows its own ceiling.* `ceilingFor` is handed to `max`, so the
 * thumb stops where the remainder runs out instead of travelling and springing
 * back. A control that undoes your drag reads as broken even when its final
 * number is correct.
 *
 * The arithmetic lives in `shares.ts` and is tested there. What is here is the
 * part that has to be *felt*: a detent every five percent, a bar that moves
 * rather than redraws, and a running total that says what it is out of.
 */
/**
 * The ladder the owner keeps, not the one this component invented.
 *
 * **This sheet used to be entirely local.** It opened at `DEFAULT_SHARES`
 * whatever the profile said, and its Save called nothing at all -- it popped
 * `settings.shares.saved` and closed. So an owner set 40/40/20, was told it had
 * been saved, reopened the sheet to 50/30/20 and went on trading 50/30/20. It
 * is the same failure `PATCH /risk-profiles/{id}` was written to end for the
 * gates sheet; this one was missed because it looked finished.
 */
/** Minutes as the owner reads them: "۱۵ دقیقه", "۲ ساعت", "۱ روز". */
function duration(c: Copy, minutes: number): string {
  if (minutes % 1440 === 0) return c.tn('settings.gates.expiry.days', minutes / 1440)
  if (minutes % 60 === 0) return c.tn('settings.gates.expiry.hours', minutes / 60)
  return c.tn('settings.gates.expiry.minutes', minutes)
}

/** The offered durations, plus the stored one when it is not among them. */
function durationOptions(options: readonly number[], current: number): number[] {
  const all = new Set(options)
  if (Number.isFinite(current) && current > 0) all.add(current)
  return [...all].sort((a, b) => a - b)
}

type TrailPatch = { trailing_enabled: boolean; trailing_rules: TrailRule[] }

const TRAIL_MODES = ['off', 'breakeven', 'step', 'custom'] as const

/**
 * Moving the stop as targets fill: off, to the entry at TP1, a step ladder, or
 * a choice per target. See `trailing.ts` for how each becomes rules.
 *
 * It reports a patch upward and saves nothing itself, like the ladder above it:
 * the sheet has one Save.
 */
function TrailingRules({
  open,
  profile,
  targets,
  onChange,
}: {
  open: boolean
  profile: RiskProfile
  /** How many targets the ladder has -- the rows the custom table shows. */
  targets: number
  onChange: (patch: TrailPatch | null) => void
}) {
  const c = useCopy()
  const stored = useMemo(() => parseRules(profile.trailing_rules), [profile.trailing_rules])
  const count = Math.max(1, Math.min(targets, MAX_TARGETS))
  const [mode, setMode] = useState<TrailMode>(() =>
    detectMode(profile.trailing_enabled, stored, count),
  )
  const [choices, setChoices] = useState<TrailChoice[]>(() => choicesFrom(stored, count))

  // Re-seed on open, so the sheet shows what is in force. `count` is left out
  // on purpose: a rung added in the ladder above must not reset a choice being
  // made here.
  useEffect(() => {
    if (!open) return
    setMode(detectMode(profile.trailing_enabled, stored, count))
    setChoices(choicesFrom(stored, count))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, profile.trailing_enabled, stored])

  // The table is as long as the ladder.
  const rows = useMemo(
    () => Array.from({ length: count }, (_, i): TrailChoice => choices[i] ?? 'none'),
    [choices, count],
  )

  const rules = useMemo(
    () =>
      mode === 'off'
        ? stored
        : mode === 'custom'
          ? rulesFromChoices(rows)
          : presetRules(mode, count),
    [mode, rows, stored, count],
  )
  const enabled = mode !== 'off' && rules.length > 0

  useEffect(() => {
    const unchanged = enabled === profile.trailing_enabled && (!enabled || sameRules(rules, stored))
    onChange(unchanged ? null : { trailing_enabled: enabled, trailing_rules: rules })
  }, [enabled, rules, stored, profile.trailing_enabled, onChange])

  const where = (choice: TrailChoice) =>
    choice === 'none'
      ? c.t('settings.trailing.stay')
      : choice === 'entry'
        ? c.t('settings.trailing.entry')
        : c.t('settings.trailing.target', { n: c.n(Number(choice.slice(2))) })

  const summary = enabled
    ? rulesFromChoices(choicesFrom(rules, count))
        .map((rule) =>
          c.t('settings.trailing.rule', {
            n: c.n(rule.index),
            to:
              rule.action === 'sl_to_entry'
                ? c.t('settings.trailing.entry')
                : c.t('settings.trailing.target', { n: c.n(rule.tp_index ?? 0) }),
          }),
        )
        .join(c.lang === 'fa' ? '، ' : ', ')
    : c.t('settings.trailing.offSummary')

  return (
    <div data-setting="trailing" className="border-line space-y-2 border-t pt-4">
      <p className="text-fg text-xs font-medium">{c.t('settings.trailing.title')}</p>
      <p className="text-fg-faint text-[10px] leading-relaxed">{c.t('settings.trailing.hint')}</p>
      <div className="scroll-x -mx-1 px-1">
        <ChipGroup
          value={mode}
          onChange={(next) => {
            haptic.select()
            if (next === 'custom' && mode !== 'custom') {
              // Begin the table from what the current choice does, so "custom"
              // starts as a small edit rather than a blank form.
              setChoices(choicesFrom(rules, count))
            }
            setMode(next)
          }}
          options={TRAIL_MODES.map((value) => ({
            value,
            label: c.t(`settings.trailing.modes.${value}`),
          }))}
        />
      </div>

      {mode === 'custom' && (
        <div className="space-y-1.5">
          {rows.map((choice, i) => (
            <div key={i} data-trail-row={i + 1} className="bg-surface-2 rounded-md px-3 py-2">
              <p className="mb-1.5 text-xs">{c.t('settings.trailing.when', { n: c.n(i + 1) })}</p>
              <div className="scroll-x -mx-1 px-1">
                <ChipGroup
                  value={choice}
                  onChange={(next) => {
                    haptic.select()
                    setChoices(() => {
                      const updated = [...rows]
                      updated[i] = next
                      return updated
                    })
                  }}
                  options={choicesFor(i + 1).map((value) => ({ value, label: where(value) }))}
                />
              </div>
            </div>
          ))}
        </div>
      )}

      <p className="text-fg-dim text-2xs leading-relaxed">{summary}</p>
    </div>
  )
}

function TargetShares({
  open,
  profileId,
  onChange,
}: {
  open: boolean
  profileId?: number
  /**
   * The ladder to save, or `null` when there is nothing to save yet.
   *
   * Reported upward rather than written here, because the sheet has one Save
   * and this is one of the settings behind it. A second Save inside the same
   * sheet asks the owner which of two buttons commits the change they just
   * made, and the honest answer was "both, separately".
   *
   * `null` covers two different not-yets -- unchanged, and mid-drag at 97% --
   * and the parent does not need to tell them apart: neither is sendable.
   */
  onChange: (shares: number[] | null) => void
}) {
  const c = useCopy()
  const { data: profiles } = useRiskProfiles()
  // Whichever profile the gates sheet is editing: the owner's defaults, or the
  // one belonging to a channel that has its own settings. It was hardcoded to
  // the default, so a channel with its own rules had every gate to itself and
  // still shared one ladder with everybody else.
  const profile = profileId
    ? profiles?.find((row) => row.profile_id === profileId)
    : (profiles?.find((row) => row.is_default) ?? profiles?.[0])

  const saved = useMemo(() => sharesOf(profile), [profile])

  const [allocation, setAllocation] = useState<Allocation>(() => ({
    shares: saved,
    locked: saved.map(() => false),
  }))
  /**
   * A stable identity per rung, which the array index is not.
   *
   * Keyed by index, deleting the second of five unmounts the *fifth* row --
   * React keeps keys 0..3 and drops the last one -- so the exit animation plays
   * on the wrong rung while every number below the deletion jumps up a slot. The
   * arithmetic is right and the picture is a lie. Ids are kept here rather than
   * in `Allocation` so the allocation stays pure numbers and stays testable.
   */
  const [ids, setIds] = useState<number[]>(() => saved.map((_, index) => index))
  const nextId = useRef(saved.length)
  const lastDetent = useRef(0)

  // Re-seed from the profile each time the sheet opens, so it shows what is
  // actually in force rather than whatever was left on screen last time -- and
  // so a save made elsewhere is not silently overwritten by a stale form.
  useEffect(() => {
    if (!open) return
    setAllocation({ shares: saved, locked: saved.map(() => false) })
    setIds(saved.map((_, index) => index))
    nextId.current = saved.length
  }, [open, saved])

  const { shares, locked } = allocation
  const sum = total(shares)

  const move = useCallback((index: number, next: number) => {
    setAllocation((current) => {
      // A tick every five percent of travel, not on every integer: one per
      // integer is a buzz, and one only on release says nothing while the thumb
      // is still moving.
      const detent = Math.round(next / 5) * 5
      if (detent !== lastDetent.current) {
        lastDetent.current = detent
        haptic.detent()
      }
      return setShare(current, index, next)
    })
  }, [])

  const apply = (produce: (a: Allocation) => Allocation) => {
    haptic.press()
    setAllocation(produce)
  }

  const addRung = () => {
    if (addTarget(allocation) === allocation) return
    apply(addTarget)
    setIds((current) => [...current, nextId.current++])
  }

  const removeRung = (index: number) => {
    if (allocation.shares.length <= MIN_TARGETS) return
    apply((a) => removeTarget(a, index))
    setIds((current) => current.filter((_, i) => i !== index))
  }

  const toggleLock = (index: number) => {
    haptic.select()
    setAllocation((current) => ({
      ...current,
      locked: current.locked.map((value, i) => (i === index ? !value : value)),
    }))
  }

  const canAdd = shares.length < MAX_TARGETS && addTarget(allocation) !== allocation
  const canRemove = shares.length > MIN_TARGETS

  const fills = ['bg-long', 'bg-long/80', 'bg-long/62', 'bg-long/48', 'bg-long/36']

  // The sum can sit off 100 while a slider is mid-drag; the server refuses that
  // and it is not a state worth sending. `changed` also keeps Save quiet on a
  // sheet nobody has touched.
  const changed = shares.length !== saved.length || shares.some((v, i) => v !== saved[i])

  // Hand the parent something sendable, or nothing. The sum can sit off 100
  // while a slider is mid-drag and the server would rightly refuse that, so it
  // never leaves this component.
  useEffect(() => {
    onChange(changed && sum === 100 ? shares : null)
  }, [changed, sum, shares, onChange])

  // The ladder as one bar. Widths spring rather than snap, so moving a slider
  // *pushes* the neighbouring legs instead of redrawing them -- which is the
  // whole reason the legs are one control and not five.
  //
  // It doubles as the folded summary, and that is what makes folding this
  // section honest: the distribution is the thing an owner glances at, and it
  // is still on the lid. What is behind the lid is the machinery for *changing*
  // it -- five sliders, five locks, five remove buttons -- which used to be six
  // hundred pixels of permanently open controls in the middle of a sheet that
  // already holds eleven settings.
  const bar = (
    <span className="flex h-6 gap-px overflow-hidden rounded-sm" dir="ltr">
      {shares.map((share, index) => (
        <motion.span
          key={ids[index]}
          className={cn(
            'grid place-items-center text-[10px] font-medium text-white',
            fills[Math.min(index, fills.length - 1)],
          )}
          animate={{ width: `${share}%` }}
          transition={respectMotion(spring.snappy)}
        >
          {share >= 12 ? `${share}%` : ''}
        </motion.span>
      ))}
    </span>
  )

  return (
    <Disclosure
      className="mt-4"
      title={c.t('settings.shares.title')}
      summary={
        <span className="flex items-baseline gap-2">
          <span className="text-fg-faint text-2xs">
            {c.tn('settings.shares.count', shares.length)}
          </span>
          {/* Only when it does not add up. A green "100%" on a lid that is
              always 100% is a badge that means nothing; a red one is the only
              reason to open this section without being asked to. */}
          {sum !== 100 && <span className="text-short tnum text-xs font-medium">{sum}%</span>}
        </span>
      }
      preview={bar}
    >
      <div className="space-y-4">
        <div className="flex gap-1.5">
          <Chip onClick={() => apply(equalise)}>{c.t('settings.shares.equal')}</Chip>
          <Chip onClick={() => apply(frontLoad)}>{c.t('settings.shares.frontLoaded')}</Chip>
        </div>

        <div className="space-y-1.5">
          <AnimatePresence initial={false} mode="popLayout">
            {shares.map((share, index) => {
              const ceiling = ceilingFor(allocation, index)
              const pinned = locked[index]
              // What a trader actually reasons about is not this rung's slice
              // but how much of the position is gone by the time it fills.
              const cumulative = shares.slice(0, index + 1).reduce((a, b) => a + b, 0)

              return (
                <motion.div
                  key={ids[index]}
                  layout
                  initial={{ opacity: 0, y: 8 }}
                  animate={{ opacity: 1, y: 0 }}
                  exit={{ opacity: 0, scale: 0.97, transition: { duration: 0.15 } }}
                  transition={respectMotion(spring.standard)}
                  className={cn(
                    'bg-surface-2 rounded-md px-3 py-2.5 transition-shadow duration-200',
                    pinned && 'ring-accent/35 ring-1',
                  )}
                >
                  <div className="mb-1.5 flex items-center gap-2">
                    <span className="min-w-0 flex-1 truncate text-sm">
                      {c.tn('settings.shares.target', index + 1)}
                    </span>

                    <span className="tnum shrink-0 text-sm font-semibold">{share}%</span>

                    <LockButton
                      pinned={pinned}
                      label={c.t(pinned ? 'settings.shares.unlock' : 'settings.shares.lock')}
                      onClick={() => toggleLock(index)}
                    />

                    <motion.button
                      type="button"
                      disabled={!canRemove}
                      aria-label={c.t('settings.shares.remove')}
                      onClick={() => removeRung(index)}
                      whileTap={
                        canRemove ? { scale: 0.88, transition: { duration: 0 } } : undefined
                      }
                      transition={respectMotion(spring.snappy)}
                      className={cn(
                        'grid size-7 shrink-0 place-items-center rounded-full transition-colors',
                        canRemove ? 'text-fg-faint' : 'text-fg-faint/25',
                      )}
                    >
                      <svg viewBox="0 0 24 24" className="size-4" fill="none" stroke="currentColor">
                        <path d="M6 12h12" strokeWidth="2" strokeLinecap="round" />
                      </svg>
                    </motion.button>
                  </div>

                  <input
                    type="range"
                    min={MIN_SHARE}
                    max={ceiling}
                    step={1}
                    value={share}
                    disabled={pinned}
                    onChange={(event) => move(index, Number(event.target.value))}
                    className={cn(
                      'accent-accent h-2 w-full',
                      pinned ? 'cursor-not-allowed opacity-40' : 'cursor-pointer',
                    )}
                    aria-label={c.tn('settings.shares.aria', index + 1)}
                  />

                  <div className="text-fg-faint mt-1 flex items-center justify-between gap-2 text-[10px]">
                    <span className="min-w-0 truncate">
                      {c.t('settings.shares.cumulative', { pct: cumulative })}
                    </span>
                    {/* Why the thumb stopped, said before it is wondered about. */}
                    {share >= ceiling && !pinned ? (
                      <span className="text-warn shrink-0">{c.t('settings.shares.atCeiling')}</span>
                    ) : null}
                  </div>
                </motion.div>
              )
            })}
          </AnimatePresence>
        </div>

        <Button block size="sm" variant="secondary" disabled={!canAdd} onClick={addRung}>
          {c.t('settings.shares.addTarget')}
        </Button>

        {/* A question with a chevron, not a lone "i". The version this
            replaces was twenty pixels of dim grey beside a paragraph, which
            read as punctuation rather than as a control -- and an explanation
            nobody taps is an explanation that is not there. */}
        <InfoNote question={c.t('settings.shares.mismatchLabel')}>
          {c.t('settings.shares.mismatch', { n: c.n(shares.length) })}
        </InfoNote>

        <p className="text-fg-faint px-1 text-2xs leading-relaxed">
          {c.tn('settings.shares.floorNote', MIN_SHARE)}
        </p>
      </div>
    </Disclosure>
  )
}

/**
 * The lock, which is the control that makes every other share exact.
 *
 * A shackle that closes, rather than swapping between two icons: the change of
 * state is then a movement, legible without being read, and the button stays
 * the same object across it.
 */
function LockButton({
  pinned,
  label,
  onClick,
}: {
  pinned: boolean
  label: string
  onClick: () => void
}) {
  return (
    <motion.button
      type="button"
      aria-pressed={pinned}
      aria-label={label}
      onClick={onClick}
      whileTap={{ scale: 0.88, transition: { duration: 0 } }}
      transition={respectMotion(spring.snappy)}
      className={cn(
        'grid size-7 shrink-0 place-items-center rounded-full transition-colors duration-200',
        pinned ? 'text-accent bg-accent-wash' : 'text-fg-faint',
      )}
    >
      <svg viewBox="0 0 24 24" className="size-4" fill="none" stroke="currentColor" aria-hidden>
        <rect x="5" y="11" width="14" height="9" rx="2" strokeWidth="1.8" />
        <motion.path
          strokeWidth="1.8"
          strokeLinecap="round"
          initial={false}
          animate={{ y: pinned ? 0 : -2, opacity: 1 }}
          transition={respectMotion(spring.snappy)}
          d={pinned ? 'M8.5 11V8a3.5 3.5 0 0 1 7 0v3' : 'M8.5 11V8a3.5 3.5 0 0 1 7 0'}
        />
      </svg>
    </motion.button>
  )
}
