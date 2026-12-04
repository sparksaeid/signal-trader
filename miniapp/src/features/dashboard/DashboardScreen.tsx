/**
 * The dashboard.
 *
 * One screen, six questions, in the order a person actually asks them:
 *
 * 1. how much do I have, and which way is it going          -- the hero
 * 2. what did today do                                      -- the day strip
 * 3. how exposed am I right now                             -- the risk arc
 * 4. is anything wrong                                      -- the alert
 * 5. what is open, and where is each one standing           -- the price tracks
 * 6. what have the channels been saying                     -- the feed
 *
 * The order is the design. Everything above the fold answers a question whose
 * answer is a number; everything below it answers one that needs a list. And the
 * two things that are not questions -- the kill switch and the refresh -- are
 * reachable without scrolling, because the moment either is wanted is the moment
 * nobody scrolls.
 *
 * **What makes this different from the trades tab.** That tab is for acting on
 * one position. This is for judging all of them at once, which is why a position
 * here is a `PriceTrack` rather than a card of figures: the question being asked
 * is "how far from the stop, how far to the next target", and that is a
 * distance, not a set of numbers.
 *
 * **Running on fixtures until 7.4.** Every shape here is one that
 * `reporting/queries.py::status_snapshot` already produces, so the API landing
 * deletes constants and changes no layout.
 */

import { motion } from 'motion/react'
import { Suspense, lazy, useCallback, useEffect, useMemo, useState } from 'react'

import { useLive } from '@/app/live'
import { usePrices } from '@/app/prices'
import { useTabs } from '@/app/tabs'
import { PriceTrack } from '@/components/chart/PriceTrack'
import { RiskArc } from '@/components/chart/RiskArc'
import { Sparkline } from '@/components/chart/Sparkline'
import { Badge, Dot } from '@/components/ui/Badge'
import { Button } from '@/components/ui/Button'
import { HoldButton } from '@/components/ui/HoldButton'
import { Money, Num, Signed, SignedPercent } from '@/components/ui/Num'
import { PullToRefresh } from '@/components/ui/PullToRefresh'
import { Segment } from '@/components/ui/Segment'
import { Skeleton } from '@/components/ui/Skeleton'
import { Card, Screen, Section } from '@/components/ui/Surface'
import { useToast } from '@/components/ui/Toast'
import { cn } from '@/design/cn'
import { haptic } from '@/design/haptics'
import { spring, stagger } from '@/design/motion'
import type { Language } from '@/shared/format'
import {
  adaptAccounts,
  adaptBalanceCurve,
  adaptCurve,
  adaptDailyCurve,
  adaptFeed,
  adaptImportantMarkets,
  adaptPositions,
  adaptToday,
  botStatus,
} from '@/features/dashboard/adapt'
import { ApiError } from '@/shared/api/client'
import { labelFor, useEnums } from '@/shared/api/enums'
import {
  useAccounts,
  useKillSwitch,
  useReport,
  useSignals,
  useSystemState,
  useRefreshAll,
} from '@/shared/api/queries'
import { useCopy, type Copy } from '@/shared/i18n/useCopy'

const EquityChart = lazy(() =>
  import('@/components/chart/EquityChart').then((module) => ({ default: module.EquityChart })),
)

type Range = '1d' | '7d' | '30d'
type ChartView = 'pnl' | 'daily' | 'balance'

const RANGE_VALUES = ['1d', '7d', '30d'] as const
const CHART_VIEWS = ['pnl', 'daily', 'balance'] as const

function calendarOf(lang: Language): string {
  return lang === 'fa' ? 'fa-IR-u-ca-persian' : 'en-GB'
}

/** Today, spelled out, on the calendar this language keeps. */
function today(lang: Language): string {
  return new Intl.DateTimeFormat(calendarOf(lang), {
    weekday: 'long',
    day: 'numeric',
    month: 'long',
  }).format(new Date())
}

/** The moment under the finger, on the same calendar. */
function stamp(lang: Language, seconds: number, withTime: boolean): string {
  const when = new Date(seconds * 1000)
  return new Intl.DateTimeFormat(
    calendarOf(lang),
    withTime
      ? { hour: '2-digit', minute: '2-digit', day: 'numeric', month: 'short' }
      : { day: 'numeric', month: 'long' },
  ).format(when)
}

/** An instant's wall-clock time in the owner's zone, e.g. "09:16". */
function clock(lang: Language, iso: string, timezone: string | undefined): string {
  const shape = { hour: '2-digit', minute: '2-digit' } as const
  try {
    return new Intl.DateTimeFormat(calendarOf(lang), { ...shape, timeZone: timezone }).format(
      new Date(iso),
    )
  } catch {
    return new Intl.DateTimeFormat(calendarOf(lang), shape).format(new Date(iso))
  }
}

function greeting(c: Copy): string {
  const hour = new Date().getHours()
  if (hour < 5) return c.t('dashboard.greeting.night')
  if (hour < 12) return c.t('dashboard.greeting.morning')
  if (hour < 17) return c.t('dashboard.greeting.noon')
  return c.t('dashboard.greeting.evening')
}

/** Enough precision to identify the tick without filling a phone-width tile. */
function priceFraction(value: number | null): number {
  if (value === null || value < 1) return 8
  if (value < 100) return 5
  if (value < 1_000) return 3
  return 2
}

// ---------------------------------------------------------------------------

export function DashboardScreen() {
  const c = useCopy()
  const [range, setRange] = useState<Range>('7d')
  const [chartView, setChartView] = useState<ChartView>('pnl')
  const [scrubbed, setScrubbed] = useState<{ time: number; value: number } | null>(null)
  const touch = useLive((state) => state.touch)
  const connection = useLive((state) => state.connection)
  const setTab = useTabs((state) => state.setActive)
  const toast = useToast()

  const { data: state, isLoading: loading } = useSystemState()
  const { data: accountRows } = useAccounts()
  // The hero's curve is the same window the reports tab draws, asked for by the
  // same key -- so switching tabs is a cache hit rather than a request.
  const { data: report } = useReport(range === '1d' ? 'today' : range)
  const prices = usePrices((store) => store.prices)
  const killSwitch = useKillSwitch()
  // The words for a deny code are the server's, in both languages.
  const { data: catalogue } = useEnums()
  const denyLabel = useCallback(
    (code: string | undefined) => labelFor(catalogue, 'deny_code', code, c.lang),
    [catalogue, c.lang],
  )

  const killed = state?.kill_switch ?? false
  const status = botStatus(state)
  const accounts = useMemo(() => adaptAccounts(state, accountRows), [state, accountRows])
  const labels = useMemo(() => new Map(accounts.map((a) => [a.id, a.label] as const)), [accounts])
  const POSITIONS = useMemo(() => adaptPositions(state, prices, labels), [state, prices, labels])
  const SUMMARY = useMemo(() => adaptToday(report), [report])
  const pnlPoints = useMemo(() => adaptCurve(report), [report])
  const dailyPoints = useMemo(() => adaptDailyCurve(report), [report])
  const balancePoints = useMemo(() => adaptBalanceCurve(report), [report])
  const curvePoints =
    chartView === 'balance' ? balancePoints : chartView === 'daily' ? dailyPoints : pnlPoints
  const { data: signals } = useSignals()
  // "n minutes ago" is worked out from a clock, and the clock has to move: it was
  // computed once when the list arrived, and a signal a quarter of an hour old
  // still said "0 minutes" until something else happened to re-render.
  const now = useNow()
  const FEED = useMemo(() => adaptFeed(signals?.items, 5, now), [signals, now])
  // Price freshness is 20 seconds, so the dashboard checks more often than the
  // human-readable feed clock. A dead socket must turn a number into a dash;
  // leaving the last digit in place would make a frozen market look live.
  const priceNow = useNow(5_000)
  const MARKETS = useMemo(
    () => adaptImportantMarkets(state, prices, priceNow),
    [state, prices, priceNow],
  )
  const ACCOUNTS = accounts
  const WATCHED_CHANNELS = state?.channels_total ?? 0
  // Whether a signal can reach real money right now. The running card said
  // "their route ends at the demo account" unconditionally -- including with
  // live trading armed and a channel set to trade.
  const TRADING_CHANNELS = state?.channels_trading ?? 0
  const REACHES_LIVE = Boolean(state?.live_trading_enabled) && TRADING_CHANNELS > 0

  // Equity is the sum of what the venues say they hold. Not derived from our
  // own trade history: a disagreement between the two is exactly what the
  // balance snapshots exist to make visible, and computing one from the other
  // would hide it.
  const live = ACCOUNTS.reduce((total, account) => total + account.balance, 0)
  // While a finger is on the chart, the figure beside the balance is the chart's
  // readout -- the alternative is a tooltip, and a tooltip on a phone is a thing
  // your own thumb covers up. **It was the balance that became the readout**,
  // and the curve is cumulative P&L after fees, not a balance: touching the
  // chart turned 99,225.79 into 335.33 under the words "total balance".
  const equity = live
  // After fees, like the curve and like the reports tab. It was the gross
  // result: +35.39 on a day fees had made 14.76 down.
  const pnl = Number(report?.net ?? 0)
  const openPnl = POSITIONS.reduce((total, position) => total + position.pnl, 0)
  const unprotected = POSITIONS.filter((position) => !position.protected)

  // `[curvePoints]`, not `[range]`. The range is upstream of the points, so
  // naming it looked equivalent -- but the points also change when the report
  // refetches, and on that path this memo returned the previous array. The
  // equity chart then held whatever curve it had drawn on the first paint for
  // as long as the tab stayed mounted.
  const curve = useMemo(() => {
    return curvePoints.map((point) => ({
      time: point.time,
      value: point.value,
    }))
  }, [curvePoints])

  const ranges = useMemo(
    () => RANGE_VALUES.map((value) => ({ value, label: c.t(`common.range.${value}`) })),
    [c],
  )
  const chartViews = useMemo(
    () => CHART_VIEWS.map((value) => ({ value, label: c.t(`dashboard.chart.${value}`) })),
    [c],
  )
  const chartValue =
    scrubbed?.value ??
    (curve.length ? curve[curve.length - 1].value : undefined) ??
    (chartView === 'balance' ? equity : chartView === 'pnl' ? pnl : 0)

  // Really refetches. This was a 700ms sleep, a `touch()` on the live clock --
  // which made the header say "synced just now" about data nobody had asked
  // for -- and a toast claiming the screen had refreshed.
  const refreshAll = useRefreshAll()
  const refresh = async () => {
    await refreshAll()
    touch()
    toast.show({ message: c.t('common.refreshed') })
  }

  return (
    <PullToRefresh onRefresh={refresh}>
      <Screen>
        {/* -- who, and when ------------------------------------------------ */}
        <Section className="pb-1">
          <motion.div
            initial={{ opacity: 0, y: 6 }}
            animate={{ opacity: 1, y: 0 }}
            transition={spring.gentle}
          >
            <h1 className="text-base font-medium">{greeting(c)}</h1>
            <p className="text-fg-faint mt-0.5 text-2xs">{today(c.lang)}</p>
          </motion.div>
        </Section>

        {/* -- how much, and which way -------------------------------------- */}
        <Section className="pb-3">
          <motion.div
            initial={{ opacity: 0, y: 10 }}
            animate={{ opacity: 1, y: 0 }}
            transition={spring.gentle}
          >
            <span className="text-fg-dim flex h-4 items-center gap-2 text-xs">
              {c.t('dashboard.totalBalance')}
            </span>

            {loading ? (
              <Skeleton height={40} width={210} className="mt-1.5" />
            ) : (
              <Money
                value={equity}
                // Held still while scrubbing: rolling digits are for a value
                // that changed on its own. Under a finger they turn a readout
                // into a slot machine.
                still={Boolean(scrubbed)}
                className="mt-1 block text-2xl leading-none font-semibold"
              />
            )}

            <div className="mt-2.5 flex items-center gap-2">
              <Signed value={pnl} className="text-md font-semibold" />
              <span
                className={cn(
                  'rounded-sm px-1.5 py-0.5 text-2xs font-medium',
                  pnl >= 0 ? 'bg-long-wash text-long' : 'bg-short-wash text-short',
                )}
              >
                <SignedPercent value={(pnl / equity) * 100} tinted={false} className="text-2xs" />
              </span>
            </div>

            <div className="mt-4">
              <div className="mb-2 flex items-center justify-between gap-3">
                <span className="text-fg-dim text-2xs">
                  {scrubbed
                    ? stamp(c.lang, scrubbed.time, range !== '30d')
                    : c.t(`dashboard.chart.${chartView}`)}
                </span>
                {chartView === 'balance' ? (
                  <Money value={chartValue} className="text-xs font-medium" />
                ) : (
                  <Signed value={chartValue} className="text-xs font-medium" />
                )}
              </div>
              {loading ? (
                <Skeleton height={168} rounded="lg" />
              ) : (
                <Suspense fallback={<Skeleton height={168} rounded="lg" />}>
                  <EquityChart
                    points={curve}
                    height={168}
                    intraday={range !== '30d'}
                    onScrub={setScrubbed}
                  />
                </Suspense>
              )}
            </div>

            <Segment
              options={chartViews}
              value={chartView}
              onChange={(next) => {
                setScrubbed(null)
                setChartView(next)
              }}
              className="mt-3"
            />

            <Segment
              options={ranges}
              value={range}
              onChange={(next) => {
                setScrubbed(null)
                setRange(next)
              }}
              className="mt-3"
            />
          </motion.div>
        </Section>

        {/* -- what today did ----------------------------------------------- */}
        <Section>
          <div className="grid grid-cols-4 gap-2">
            <DayStat
              label={c.t('dashboard.day.wins')}
              value={SUMMARY.wins}
              tone="long"
              index={0}
              c={c}
            />
            <DayStat
              label={c.t('dashboard.day.losses')}
              value={SUMMARY.losses}
              tone="short"
              index={1}
              c={c}
            />
            <DayStat label={c.t('dashboard.day.signals')} value={SUMMARY.signals} index={2} c={c} />
            <DayStat label={c.t('dashboard.day.denied')} value={SUMMARY.denied} index={3} c={c} />
          </div>
          {/* The four count two different things, and read as a contradiction
              without saying so: "1 signal" beside "1 win, 1 loss" on a day two
              of yesterday's positions closed. Reported by the owner, 2026-09-14. */}
          <p className="text-fg-faint mt-2 text-2xs leading-relaxed">
            {c.t('dashboard.day.note', { open: c.n(SUMMARY.open) })}
          </p>
        </Section>

        {/* -- the two controls that must never need scrolling --------------- */}
        <Section>
          <Card className="p-4">
            <div className="mb-3">
              {/* Three states, not two. This read the kill switch alone, so a
                  `/pause` from the bot refused every signal for an hour while
                  the card said "running", green. */}
              <Dot
                tone={
                  status.kind === 'running' ? 'long' : status.kind === 'paused' ? 'warn' : 'short'
                }
                label={
                  status.kind === 'running'
                    ? c.t('dashboard.bot.running')
                    : status.kind === 'paused'
                      ? c.t('dashboard.bot.paused', {
                          until: clock(c.lang, status.until, state?.timezone),
                        })
                      : c.t('dashboard.bot.stopped')
                }
              />
              <p className="text-fg-faint mt-1.5 text-2xs leading-relaxed">
                {status.kind === 'running'
                  ? REACHES_LIVE
                    ? c.tn('dashboard.bot.runningLive', TRADING_CHANNELS)
                    : c.tn('dashboard.bot.runningWatch', WATCHED_CHANNELS)
                  : status.kind === 'paused'
                    ? c.t('dashboard.bot.pausedBody')
                    : c.t('dashboard.bot.stoppedBody')}
              </p>
            </div>

            <div className="flex items-center justify-between gap-4">
              {/* Exposure as a gauge, not a bar: this is a level, not progress,
                  and the segments say which account is using the room. */}
              <RiskArc
                slices={ACCOUNTS.filter((account) => account.notional > 0).map((account) => ({
                  label: account.label,
                  value: account.notional,
                }))}
                cap={Math.max(
                  1,
                  ACCOUNTS.reduce((sum, a) => sum + a.notional, 0),
                )}
                size={132}
              />

              <div className="flex flex-col items-center gap-2">
                <HoldButton
                  label={killed ? c.t('dashboard.kill.release') : c.t('dashboard.kill.stop')}
                  danger={!killed}
                  // No second press while the first is still in flight. Two
                  // requests crossing would leave the switch in whichever state
                  // the network happened to deliver last.
                  disabled={killSwitch.isPending}
                  onComplete={() => {
                    const engaging = !killed
                    // The toast reports what the *server* did, not what was
                    // asked for. Announcing "trading stopped" on a request that
                    // failed is the worst sentence this app could show: the
                    // owner walks away believing the switch is down.
                    killSwitch.mutate(engaging, {
                      onSuccess: (next) => {
                        toast.show({
                          message: next.kill_switch
                            ? c.t('dashboard.kill.engaged')
                            : c.t('dashboard.kill.resumed'),
                          tone: next.kill_switch ? 'error' : 'success',
                        })
                      },
                      onError: (failure) => {
                        toast.show({
                          message:
                            failure instanceof ApiError && failure.localised
                              ? failure.localised
                              : c.t('dashboard.kill.failed'),
                          tone: 'error',
                        })
                      },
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
                <span className="text-fg-faint text-[10px]">{c.t('common.hold')}</span>
              </div>
            </div>
          </Card>
        </Section>

        {/* -- is anything wrong -------------------------------------------- */}
        {unprotected.length > 0 && (
          <Section className="pb-5">
            <motion.button
              type="button"
              onClick={() => {
                haptic.warn()
                setTab('positions')
              }}
              initial={{ opacity: 0, y: -6 }}
              animate={{ opacity: 1, y: 0 }}
              transition={spring.standard}
              whileTap={{ scale: 0.985, transition: { duration: 0 } }}
              className="bg-short-wash border-short/25 flex w-full items-center gap-3 rounded-lg border px-3.5 py-3 text-start"
            >
              <span className="bg-short/15 text-short grid size-8 shrink-0 place-items-center rounded-full">
                <svg viewBox="0 0 24 24" className="size-4" fill="none" stroke="currentColor">
                  <path d="M12 8v5" strokeWidth="2" strokeLinecap="round" />
                  <circle cx="12" cy="16.5" r="1.1" fill="currentColor" stroke="none" />
                  <circle cx="12" cy="12" r="9" strokeWidth="1.6" />
                </svg>
              </span>
              <span className="min-w-0 flex-1">
                <span className="text-short block text-xs font-medium">
                  {c.tn('dashboard.unprotected.title', unprotected.length, {
                    // The separator is punctuation, and punctuation is language:
                    // an Arabic comma between English symbol names reads as a
                    // rendering fault.
                    symbols: unprotected
                      .map((position) => position.symbol)
                      .join(c.lang === 'fa' ? '، ' : ', '),
                  })}
                </span>
                <span className="text-fg-faint mt-0.5 block text-2xs">
                  {c.t('dashboard.unprotected.body')}
                </span>
              </span>
              <span className="text-fg-faint shrink-0 text-xs">›</span>
            </motion.button>
          </Section>
        )}

        {/* -- only the markets the owner has money or an order in ------------ */}
        {MARKETS.length > 0 && (
          <Section
            title={c.t('dashboard.markets.title')}
            action={
              <Dot
                tone={
                  connection === 'live' ? 'long' : connection === 'connecting' ? 'warn' : 'short'
                }
                label={c.t(`conn.${connection}`)}
              />
            }
          >
            <p className="text-fg-faint -mt-1 mb-3 px-1 text-2xs leading-relaxed">
              {c.t('dashboard.markets.hint')}
            </p>
            <div className="grid grid-cols-2 gap-2">
              {MARKETS.map((market, index) => (
                <motion.button
                  type="button"
                  key={market.symbol}
                  onClick={() => {
                    haptic.press()
                    setTab('positions')
                  }}
                  initial={{ opacity: 0, y: 8 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{ ...spring.standard, delay: stagger(index) }}
                  whileTap={{ scale: 0.985, transition: { duration: 0 } }}
                  className="bg-surface border-line min-w-0 rounded-lg border p-3 text-start shadow-[var(--shadow)]"
                >
                  <div className="flex min-w-0 items-baseline justify-between gap-2">
                    <span className="truncate text-sm font-semibold" dir="ltr">
                      {market.ticker}
                    </span>
                    <span className="text-fg-faint shrink-0 text-[10px]" dir="ltr">
                      {market.quote}
                    </span>
                  </div>
                  <Num
                    value={market.price}
                    fraction={priceFraction(market.price)}
                    className="mt-2 block truncate text-md font-semibold"
                  />
                  <div className="mt-2 flex min-h-5 flex-wrap gap-1">
                    {market.open > 0 && <Badge tone="long">{c.t('trades.bucket.open')}</Badge>}
                    {market.pending > 0 && (
                      <Badge tone="neutral">{c.t('trades.bucket.pending')}</Badge>
                    )}
                  </div>
                  <span className="text-fg-faint mt-1.5 block truncate text-[10px]">
                    {market.price === null
                      ? c.t('dashboard.markets.waiting')
                      : market.priceSource
                        ? c.t(`trades.priceSource.${market.priceSource}`)
                        : c.t('dashboard.markets.synced')}
                  </span>
                </motion.button>
              ))}
            </div>
          </Section>
        )}

        {/* -- accounts ------------------------------------------------------ */}
        <Section title={c.t('dashboard.accounts')}>
          <div className="scroll-x -mx-4 flex gap-3 px-4 pb-1">
            {ACCOUNTS.map((account, index) => (
              <motion.div
                key={account.id}
                initial={{ opacity: 0, x: 12 }}
                animate={{ opacity: 1, x: 0 }}
                transition={{ ...spring.standard, delay: stagger(index) }}
                className="bg-surface border-line min-w-[10rem] shrink-0 rounded-lg border p-3 shadow-[var(--shadow)]"
              >
                <div className="mb-2 flex items-center justify-between gap-2">
                  <span className="truncate text-xs font-medium">{account.label}</span>
                  <Badge tone={account.env === 'live' ? 'warn' : 'neutral'}>
                    {c.t(`enums.env.${account.env}`)}
                  </Badge>
                </div>
                <div className="flex items-baseline gap-1.5">
                  <Money value={account.balance} className="text-md font-semibold" />
                  <span className="text-fg-faint text-[10px]">{account.asset}</span>
                </div>
                {account.venue === 'BingX' && account.env === 'demo' && (
                  <p className="text-fg-faint mt-1 text-[10px] leading-relaxed">
                    {c.t('dashboard.demoMarket')}
                  </p>
                )}
                <div className="mt-1.5 h-6">
                  {account.trend.length > 1 ? (
                    <Sparkline points={account.trend} width={136} height={24} strokeWidth={1.5} />
                  ) : (
                    <div className="text-fg-faint pt-1 text-2xs">{c.t('dashboard.noHistory')}</div>
                  )}
                </div>
                <div className="mt-1.5 flex items-center justify-between">
                  <Dot
                    tone={account.health}
                    label={
                      account.health === 'long'
                        ? c.t('dashboard.healthy')
                        : c.t('dashboard.unknownHealth')
                    }
                  />
                  <span className="text-fg-faint text-2xs">
                    {c.tn('dashboard.openCount', account.open)}
                  </span>
                </div>
              </motion.div>
            ))}
          </div>
        </Section>

        {/* -- where each position is standing ------------------------------- */}
        <Section
          title={c.t('dashboard.openPositions')}
          action={<Signed value={openPnl} className="text-sm font-semibold" />}
        >
          <Card>
            {POSITIONS.map((position, index) => (
              <motion.button
                type="button"
                key={position.id}
                onClick={() => {
                  haptic.press()
                  setTab('positions')
                }}
                initial={{ opacity: 0, y: 8 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ ...spring.standard, delay: stagger(index) }}
                whileTap={{ scale: 0.99, transition: { duration: 0 } }}
                className="border-line block w-full border-b px-4 py-3.5 text-start last:border-b-0"
              >
                <div className="mb-1 flex items-center justify-between gap-3">
                  <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
                    <span className="shrink-0 text-sm font-medium">{position.symbol}</span>
                    <Badge tone={position.side}>{c.t(`enums.side.${position.side}`)}</Badge>
                    {!position.protected && (
                      <Badge tone="warn">{c.t('dashboard.unprotectedBadge')}</Badge>
                    )}
                  </span>
                  <Signed value={position.pnl} className="shrink-0 text-sm font-semibold" />
                </div>

                <div className="text-fg-faint mb-3 flex items-center gap-2 text-2xs">
                  <span>{position.account}</span>
                  <span>·</span>
                  <Signed value={position.pnlPercent} suffix="%" className="text-2xs" />
                  {position.priceSource && (
                    <>
                      <span>·</span>
                      <span>{c.t(`trades.priceSource.${position.priceSource}`)}</span>
                    </>
                  )}
                </div>

                {/* The whole position, as a distance. */}
                <PriceTrack
                  side={position.side}
                  entry={position.entry}
                  stop={position.stop}
                  mark={position.mark}
                  targets={position.targets}
                />

                {/* LTR, like the track above it: the stop is drawn at the left
                    end, so its label has to be at the left end too. An RTL row
                    here put "stop" under the targets, which is the kind of
                    mismatch that makes a chart quietly untrustworthy. */}
                <div
                  dir="ltr"
                  className="text-fg-faint mt-3 flex items-center justify-between text-[10px]"
                >
                  {/* The row is LTR so the ends line up with the track; each
                      label is RTL again so the Persian inside still reads the
                      way Persian reads. Direction is about placement here and
                      about language there, and they are not the same thing. */}
                  <span dir={c.textDir}>{c.t('dashboard.stop')}</span>
                  <span dir={c.textDir}>
                    {c.t('dashboard.targetsHit', {
                      hit: c.n(position.targets.filter((target) => target.filled).length),
                      total: c.n(position.targets.length),
                    })}
                  </span>
                </div>
              </motion.button>
            ))}
          </Card>
        </Section>

        {/* -- what the channels said ---------------------------------------- */}
        <Section
          title={c.t('dashboard.feed')}
          action={
            <Button size="sm" variant="ghost" onClick={() => setTab('signals')}>
              {c.t('common.all')}
            </Button>
          }
        >
          <Card>
            {FEED.map((item, index) => (
              <motion.div
                key={item.id}
                initial={{ opacity: 0, y: 6 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ ...spring.standard, delay: stagger(index) }}
                className="border-line flex items-center gap-3 border-b px-4 py-2.5 last:border-b-0"
              >
                <span
                  className={cn(
                    'size-1.5 shrink-0 rounded-full',
                    item.outcome === 'traded' ? 'bg-long' : 'bg-fg-faint',
                  )}
                  aria-hidden
                />
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-sm">{item.symbol}</span>
                  <span className="text-fg-faint block truncate text-2xs">
                    {item.channel ?? denyLabel(item.why)}
                  </span>
                </span>
                <span className="text-fg-faint shrink-0 text-2xs">{elapsed(c, item.ago)}</span>
              </motion.div>
            ))}
          </Card>
        </Section>
      </Screen>
    </PullToRefresh>
  )
}

// ---------------------------------------------------------------------------

/** The time, moved on every thirty seconds -- enough for "n minutes ago". */
function useNow(everyMs = 30_000): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), everyMs)
    return () => window.clearInterval(timer)
  }, [everyMs])
  return now
}

/** "۵۱۶ دقیقه" read as "۸ ساعت": minutes, then hours, then days. */
function elapsed(c: Copy, minutes: number): string {
  if (minutes < 60) return c.tn('trades.age.minutes', minutes)
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return c.tn('trades.age.hours', hours)
  return c.tn('trades.age.days', Math.floor(hours / 24))
}

function DayStat({
  label,
  value,
  tone,
  index,
  c,
}: {
  label: string
  value: number
  tone?: 'long' | 'short'
  index: number
  c: Copy
}) {
  return (
    <motion.div
      initial={{ opacity: 0, y: 8 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ ...spring.standard, delay: stagger(index) }}
      className="bg-surface border-line rounded-md border px-2 py-2.5 text-center"
    >
      <div
        className={cn(
          'tnum text-md leading-none font-semibold',
          tone === 'long' && 'text-long',
          tone === 'short' && 'text-short',
        )}
      >
        {c.n(value)}
      </div>
      <div className="text-fg-faint mt-1 text-[10px]">{label}</div>
    </motion.div>
  )
}
