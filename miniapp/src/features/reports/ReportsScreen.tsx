/**
 * The reports tab.
 *
 * A signal-trading bot has exactly two questions worth reporting on, and every
 * other statistic is in service of one of them:
 *
 *   1. **is the system working** -- and the honest answer is expectancy, not a
 *      win rate;
 *   2. **which channel is worth following** -- which is the only decision this
 *      screen can actually lead to.
 *
 * **Expectancy is the headline, not the win rate.** Sixty percent wins is
 * excellent at two R and catastrophic at a third of an R, and the two look
 * identical on a summary card. Average R per trade collapses both into the one
 * number that answers "should this keep running", and the `RDistribution`
 * underneath shows the shape that number came from -- including the bars past
 * -1R, which are trades that lost more than they were allowed to and are the
 * most diagnostic thing on the screen.
 *
 * **The channel scorecard is the decision.** Net P&L per channel ranks them and
 * says nothing: +1,640 over 38 trades and +780 over 24 are not obviously
 * different until you divide. Trades, win rate, average R and net together are
 * what make "stop following this one" a defensible call rather than a hunch --
 * and each row's mode chip says whether it is even reaching real money yet.
 *
 * **Net is after fees, everywhere on this screen** -- the header, each trade, the
 * curve, best and worst -- and the costs card shows the fees it took out. Only
 * the header was, once, and the client's report said +35.39 while fees had made
 * the account 14.76 down. Funding is inside realized P&L by decision
 * (assumption 4).
 *
 * Fixtures until 7.4; every figure here is derived from the trade list rather
 * than hardcoded, so it cannot drift and 7.4 can swap the source without moving
 * the layout.
 */

import { motion } from 'motion/react'
import { Suspense, lazy, useMemo, useState } from 'react'

import { RDistribution } from '@/components/chart/RDistribution'
import { Badge, Chip } from '@/components/ui/Badge'
import { Button } from '@/components/ui/Button'
import { Money, Num, Percent, Signed } from '@/components/ui/Num'
import { PullToRefresh } from '@/components/ui/PullToRefresh'
import { Segment } from '@/components/ui/Segment'
import { Skeleton } from '@/components/ui/Skeleton'
import { Swap } from '@/components/ui/Swap'
import { EmptyState, ErrorState } from '@/components/ui/States'
import { Card, Screen, Section } from '@/components/ui/Surface'
import { useToast } from '@/components/ui/Toast'
import { cn } from '@/design/cn'
import { prefersReducedMotion, respectMotion, spring, stagger } from '@/design/motion'
import {
  type AdaptedClosed,
  adaptClosed,
  adaptCosts,
  adaptCurve,
  adaptExits,
} from '@/features/reports/adapt'
import { ApiError, api } from '@/shared/api/client'
import { useRefreshAll, useReport } from '@/shared/api/queries'
import { useCopy, type Copy } from '@/shared/i18n/useCopy'

const EquityChart = lazy(() =>
  import('@/components/chart/EquityChart').then((module) => ({ default: module.EquityChart })),
)

type Range = '7d' | '30d' | '90d'
type Rank = 'net' | 'expectancy' | 'volume'

const RANGE_VALUES = ['7d', '30d', '90d'] as const
const RANK_VALUES: Rank[] = ['expectancy', 'net', 'volume']

/** One closed trade, reduced to what a report needs. Produced by `adapt.ts`. */
type Closed = AdaptedClosed

/**
 * An exit's colour, for the bar and its dot. Targets are green, a stop or a
 * liquidation red, and the rest -- by hand, on the venue, expired -- neither.
 * What each exit is *called* comes from `enums.exit.*` in both languages.
 */
function exitColour(exit: Closed['exit']): string {
  if (exit === 'tp') return 'bg-long'
  if (exit === 'trailing') return 'bg-long/55'
  if (exit === 'sl' || exit === 'liquidation') return 'bg-short'
  return 'bg-fg-faint'
}

// ---------------------------------------------------------------------------

export function ReportsScreen() {
  const c = useCopy()
  const refresh = useRefreshAll()
  const [range, setRange] = useState<Range>('30d')
  const [rank, setRank] = useState<Rank>('expectancy')
  const [sending, setSending] = useState(false)
  const toast = useToast()

  const { data: report, isLoading, isError, error, refetch } = useReport(range)
  const trades = useMemo(() => adaptClosed(report), [report])
  const costs = useMemo(() => adaptCosts(report), [report])

  const ranges = useMemo(
    () => RANGE_VALUES.map((value) => ({ value, label: c.t(`common.range.${value}`) })),
    [c],
  )
  const ranks = useMemo(
    () => RANK_VALUES.map((value) => ({ value, label: c.t(`reports.rank.${value}`) })),
    [c],
  )

  const stats = useMemo(() => {
    const wins = trades.filter((t) => t.r > 0)
    const losses = trades.filter((t) => t.r <= 0)
    const grossWin = wins.reduce((sum, t) => sum + t.net, 0)
    const grossLoss = Math.abs(losses.reduce((sum, t) => sum + t.net, 0))
    return {
      // Net, the win rate and best and worst are the server's, over every
      // closed trade. They were summed here from the rows that carry an R, so a
      // trade with no recorded risk -- which adapt.ts promises stays in the
      // totals -- fell out of all four.
      net: Number(report?.net ?? 0),
      n: report?.trades ?? trades.length,
      winRate: Number(report?.win_rate ?? 0),
      // The headline. Average R per trade *including* the losers -- which is
      // what "should this keep running" actually depends on.
      expectancy: trades.length ? trades.reduce((sum, t) => sum + t.r, 0) / trades.length : 0,
      profitFactor: grossLoss > 0 ? grossWin / grossLoss : grossWin,
      // Money, peak to trough on the running total -- what holding the account
      // felt like. It was drawn with a percent sign: the client's report said
      // "-299.9%" for a drawdown of 299.93 USDT.
      drawdown: -Number(report?.max_drawdown ?? 0),
      best: Number(report?.best ?? 0),
      worst: Number(report?.worst ?? 0),
    }
  }, [trades, report])

  const exits = useMemo(() => adaptExits(report), [report])

  const channels = useMemo(() => {
    const groups = new Map<string, Closed[]>()
    for (const trade of trades) {
      groups.set(trade.channel, [...(groups.get(trade.channel) ?? []), trade])
    }
    const rows = [...groups.entries()].map(([name, rowTrades]) => ({
      name,
      mode: rowTrades[0].mode,
      n: rowTrades.length,
      net: rowTrades.reduce((sum, t) => sum + t.net, 0),
      winRate: (rowTrades.filter((t) => t.r > 0).length / rowTrades.length) * 100,
      expectancy: rowTrades.reduce((sum, t) => sum + t.r, 0) / rowTrades.length,
    }))
    if (rank === 'net') rows.sort((a, b) => b.net - a.net)
    else if (rank === 'volume') rows.sort((a, b) => b.n - a.n)
    else rows.sort((a, b) => b.expectancy - a.expectancy)
    return rows
  }, [trades, rank])

  const curve = useMemo(() => adaptCurve(report), [report])

  if (isError) {
    // Distinct from "nothing traded in this window", which is what an empty
    // report says. Reading a failed request as "no trades" would be reading it
    // as a fact about the account.
    return (
      <Screen>
        <ErrorState
          correlationId={error instanceof ApiError ? error.correlationId : undefined}
          body={error instanceof ApiError ? error.localised : undefined}
          onRetry={() => void refetch()}
        />
      </Screen>
    )
  }

  if (isLoading) {
    return (
      <Screen>
        <Section className="space-y-3 pt-3" aria-busy>
          {[0, 1, 2].map((i) => (
            <div key={i} className="bg-surface h-32 animate-pulse rounded-2xl" />
          ))}
        </Section>
      </Screen>
    )
  }

  if ((report?.trades ?? 0) === 0) {
    return (
      <Screen>
        <EmptyState title={c.t('reports.emptyTitle')} body={c.t('reports.emptyBody')} />
      </Screen>
    )
  }

  return (
    <PullToRefresh
      // Really refetches. This was a 700ms sleep and a toast that said
      // "refreshed" -- on the one gesture an owner makes because the screen
      // already looks wrong.
      onRefresh={async () => {
        await refresh()
        toast.show({ message: c.t('common.refreshed') })
      }}
    >
      <Screen>
        <Section className="pb-3">
          <Segment options={ranges} value={range} onChange={setRange} />
        </Section>

        {/* -- is the system working -------------------------------------- */}
        <Section className="pb-3">
          <Card className="p-4">
            <div className="flex items-baseline justify-between">
              <span className="text-fg-dim text-xs">{c.t('reports.netProfit')}</span>
              <span className="text-fg-faint text-2xs">
                {c.tn('reports.closedTrades', stats.n)}
              </span>
            </div>
            <Signed value={stats.net} className="mt-0.5 block text-xl font-semibold" />

            {/* The one sentence the whole screen is for. */}
            <div className="bg-surface-2 mt-3 flex items-center justify-between rounded-md px-3.5 py-3">
              <div className="min-w-0">
                <span className="text-fg-dim text-2xs">{c.t('reports.expectancy')}</span>
                <p className="text-fg-faint mt-0.5 text-[10px]">{c.t('reports.expectancyHint')}</p>
              </div>
              <Signed
                value={stats.expectancy}
                suffix="R"
                fraction={2}
                className="shrink-0 text-md font-semibold"
              />
            </div>

            <div className="mt-4">
              <Suspense fallback={<Skeleton height={160} rounded="lg" />}>
                <EquityChart points={curve} height={160} intraday={range === '7d'} />
              </Suspense>
            </div>
          </Card>
        </Section>

        {/* -- the shape those outcomes had -------------------------------- */}
        <Section title={c.t('reports.distribution')}>
          <Card className="p-4">
            <p className="text-fg-faint mb-3.5 text-2xs leading-relaxed">
              {c.t('reports.distributionHint')}
            </p>
            <RDistribution values={trades.map((trade) => trade.r)} />
          </Card>
        </Section>

        {/* -- four numbers, and none of them alone ------------------------ */}
        <Section title={c.t('reports.stats')}>
          {/* Every one of these four is a different number at a different
              range, so the whole panel is the thing that changed -- not four
              numbers that happened to change together. */}
          <Swap as={range} className="grid grid-cols-2 gap-2.5">
            <Stat
              label={c.t('reports.winRate')}
              node={<Percent value={stats.winRate} fraction={1} />}
            />
            <Stat
              label={c.t('reports.profitFactor')}
              node={<Num value={stats.profitFactor} fraction={2} />}
            />
            <Stat
              label={c.t('reports.drawdown')}
              node={<Signed value={stats.drawdown} />}
              hint={c.t('reports.drawdownHint')}
            />
            <Stat
              label={c.t('reports.bestWorst')}
              node={
                <span className="flex items-baseline gap-1.5">
                  <Signed value={stats.best} fraction={0} className="text-md" />
                  <span className="text-fg-faint text-2xs">/</span>
                  <Signed value={stats.worst} fraction={0} className="text-md" />
                </span>
              }
            />
          </Swap>
        </Section>

        {/* -- how they ended --------------------------------------------- */}
        <Section title={c.t('reports.exits')}>
          <Card className="p-4">
            <div className="mb-3 flex h-2 overflow-hidden rounded-full" dir="ltr">
              {exits.map((entry, index) => (
                <motion.span
                  key={entry.exit}
                  className={exitColour(entry.exit)}
                  initial={prefersReducedMotion() ? false : { width: 0 }}
                  animate={{ width: `${(entry.n / stats.n) * 100}%` }}
                  transition={{ ...spring.standard, delay: stagger(index) }}
                />
              ))}
            </div>
            <div className="space-y-1.5">
              {exits.map((entry) => (
                <div key={entry.exit} className="flex items-center justify-between">
                  <span className="flex items-center gap-2">
                    <span className={cn('size-1.5 rounded-full', exitColour(entry.exit))} />
                    <span className="text-sm">{c.t(`enums.exit.${entry.exit}`)}</span>
                  </span>
                  <span className="text-fg-faint text-2xs">
                    {c.n(entry.n)} · <Percent value={(entry.n / stats.n) * 100} fraction={0} />
                  </span>
                </div>
              ))}
            </div>
          </Card>
        </Section>

        {/* -- which channel is worth following ---------------------------- */}
        <Section
          title={c.t('reports.scorecard')}
          action={
            <span className="text-fg-faint text-2xs">
              {ranks.find((option) => option.value === rank)?.label}
            </span>
          }
        >
          <div className="scroll-x -mx-4 mb-3 flex gap-2 px-4">
            {ranks.map((option) => (
              <Chip
                key={option.value}
                selected={rank === option.value}
                onClick={() => setRank(option.value)}
              >
                {option.label}
              </Chip>
            ))}
          </div>

          <Card>
            {channels.map((row, index) => (
              <ChannelRow key={row.name} row={row} index={index} c={c} />
            ))}
          </Card>

          <p className="text-fg-faint mt-2.5 px-1 text-[10px] leading-relaxed">
            {c.t('reports.scorecardNote', { more: c.n(38), fewer: c.n(24) })}
          </p>
        </Section>

        {/* -- costs, deliberately outside net ---------------------------- */}
        <Section title={c.t('reports.costs')}>
          <Card className="p-4">
            <div className="flex items-center justify-between">
              <span className="text-fg-dim text-xs">{c.t('reports.fees')}</span>
              <Money value={-costs.fees} className="text-short text-sm" />
            </div>
            <div className="mt-2 flex items-center justify-between">
              <span className="text-fg-dim text-xs">{c.t('reports.funding')}</span>
              <Signed value={costs.funding} className="text-sm" />
            </div>
            <p className="text-fg-faint mt-3 text-2xs leading-relaxed">
              {c.t('reports.costsNote')}
            </p>
          </Card>
        </Section>

        <Section>
          {/* It toasted "ready to download" and made no request at all. The
              server now builds the file and the bot sends it to the owner's
              chat, which every Telegram client can open and save. */}
          <Button
            block
            size="md"
            loading={sending}
            onClick={async () => {
              setSending(true)
              try {
                await api(`/api/v1/reports/export/send?range=${range}`, { method: 'POST' })
                toast.success(c.t('reports.csvSent'))
              } catch (err) {
                toast.error(
                  err instanceof ApiError && err.localised
                    ? err.localised
                    : c.t('reports.csvFailed'),
                )
              } finally {
                setSending(false)
              }
            }}
          >
            {c.t('reports.csv')}
          </Button>
        </Section>
      </Screen>
    </PullToRefresh>
  )
}

// ---------------------------------------------------------------------------

function Stat({ label, node, hint }: { label: string; node: React.ReactNode; hint?: string }) {
  return (
    <Card className="p-3.5">
      <div className="text-fg-dim text-2xs">{label}</div>
      <div className="text-md mt-1 font-semibold">{node}</div>
      {hint ? <div className="text-fg-faint mt-0.5 text-2xs">{hint}</div> : null}
    </Card>
  )
}

/**
 * One channel, with the four numbers that make "keep following this" a decision.
 *
 * The expectancy bar is the only thing drawn, because it is the only one worth
 * comparing at a glance -- and it diverges from a centre line, so a channel that
 * loses money on average is visibly on the wrong side rather than merely having
 * a shorter bar.
 */
function ChannelRow({
  row,
  index,
  c,
}: {
  row: {
    name: string
    mode: 'trading' | 'monitoring'
    n: number
    net: number
    winRate: number
    expectancy: number
  }
  index: number
  c: Copy
}) {
  const positive = row.expectancy >= 0
  return (
    // `layout`, so changing the ranking *moves* the channels rather than
    // redrawing them in a new order. Which channel climbed is the answer the
    // control was asked for, and a redraw throws it away.
    <motion.div
      layout
      transition={respectMotion(spring.standard)}
      className="border-line border-b px-4 py-3.5 last:border-b-0"
    >
      <div className="mb-2 flex items-center justify-between gap-3">
        <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
          <span className="min-w-0 truncate text-sm font-medium">{row.name}</span>
          <Badge tone={row.mode === 'trading' ? 'long' : 'neutral'}>
            {c.t(`enums.channelMode.${row.mode}`)}
          </Badge>
        </span>
        <Signed value={row.net} className="shrink-0 text-sm font-semibold" />
      </div>

      <div className="text-fg-faint mb-2 flex items-center gap-3 text-2xs">
        <span>{c.tn('reports.rowTrades', row.n)}</span>
        <span>·</span>
        <span>
          {c.t('reports.rowWinRate')}{' '}
          <Percent value={row.winRate} fraction={0} className="text-2xs" />
        </span>
        <span>·</span>
        <span>
          {c.t('reports.rowPerTrade')}{' '}
          <Signed value={row.expectancy} suffix="R" fraction={2} className="text-2xs" />
        </span>
      </div>

      <div className="relative h-1.5" dir="ltr">
        <span className="bg-surface-3 absolute inset-0 rounded-full" />
        <span className="bg-line-strong absolute inset-y-0 left-1/2 w-px" />
        <motion.span
          className={cn('absolute inset-y-0 rounded-full', positive ? 'bg-long' : 'bg-short')}
          style={positive ? { left: '50%' } : { right: '50%' }}
          initial={prefersReducedMotion() ? false : { width: 0 }}
          animate={{ width: `${Math.min(50, (Math.abs(row.expectancy) / 1.5) * 50)}%` }}
          transition={{ ...spring.gentle, delay: stagger(index) }}
        />
      </div>
    </motion.div>
  )
}
