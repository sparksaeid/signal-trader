/**
 * The trades tab.
 *
 * The dashboard judges every position at once. This tab is for acting on one --
 * so where the dashboard shows a distance, this shows the distance *and* the
 * numbers, and puts the three actions worth taking within a thumb of them.
 *
 * **The header answers a question the app has never answered: how much is on the
 * table right now.** Sum, across every open position, of what it would cost if
 * its stop were hit. That figure is the entire point of the risk engine -- every
 * gate, every sizing rule and every notional cap exists to keep it where the
 * owner wants it -- and until now it lived only in the sizing code, never on a
 * screen. Unrealized P&L answers "how am I doing"; this answers "what am I
 * actually risking", which is the question that should be asked first and
 * usually is not.
 *
 * **Each bucket gets its own card, because each answers a different question.**
 * Open asks *where is this going*. Pending asks *why has this not started* --
 * which is a distance to the entry price and a waiting time, and nothing else.
 * Closed asks *what happened* -- exit reason, R multiple, how long it took. A
 * single card shape for all three would be a card that answers none of them
 * well; the earlier version used the open shape for all three and left the
 * pending and closed columns showing zeros.
 *
 * **Sorting is by risk first, not by P&L.** The default order puts whatever is
 * nearest its stop at the top, because that is the position most likely to need
 * a decision. Sorting by profit is offered and is not the default: the biggest
 * winner is rarely the thing that needs attention.
 *
 * Running on fixtures until 7.4, in the shapes the repositories already produce.
 */

import { AnimatePresence, motion } from 'motion/react'
import { useMemo, useState } from 'react'

import { usePrices } from '@/app/prices'
import { PriceTrack } from '@/components/chart/PriceTrack'
import { Badge, Chip, Dot } from '@/components/ui/Badge'
import { Button } from '@/components/ui/Button'
import { HoldButton } from '@/components/ui/HoldButton'
import { Money, Num, Signed } from '@/components/ui/Num'
import { PullToRefresh } from '@/components/ui/PullToRefresh'
import { Segment } from '@/components/ui/Segment'
import { Sheet } from '@/components/ui/Sheet'
import { EmptyState, ErrorState } from '@/components/ui/States'
import { Card, Row, Screen, Section } from '@/components/ui/Surface'
import { useToast } from '@/components/ui/Toast'
import { cn } from '@/design/cn'
import { haptic } from '@/design/haptics'
import { prefersReducedMotion, respectMotion, spring, stagger } from '@/design/motion'
import {
  type AdaptedTrade,
  type TimelineEvent,
  adaptTrades,
  buildTimeline,
} from '@/features/positions/adapt'
import { type EnumCatalogue, labelFor, useEnums } from '@/shared/api/enums'
import { ApiError } from '@/shared/api/client'
import {
  useCancelTrade,
  useClosePosition,
  useRefreshAll,
  useMoveStop,
  useSignal,
  useTimeZone,
  useTrade,
  useTrades,
} from '@/shared/api/queries'
import { dateTime, timeOnly } from '@/shared/format'
import { useCopy, type Copy } from '@/shared/i18n/useCopy'

type Bucket = 'open' | 'pending' | 'closed'
type Sort = 'risk' | 'pnl' | 'new'

/**
 * What a card renders.
 *
 * Produced by `adapt.ts` from the server's `TradeSummary` plus whatever price
 * the live socket last pushed. The shape is the screen's, not the API's, and
 * the conversion lives in one tested place rather than in every component --
 * see the note at the top of that file.
 */
type Trade = AdaptedTrade

const EXIT_TONES: Record<NonNullable<Trade['exit']>, 'long' | 'short' | 'neutral'> = {
  tp: 'long',
  sl: 'short',
  // A trailed stop that fills is a win banked, not a loss taken. Colouring
  // it by the order type rather than by the outcome would say otherwise.
  trailing: 'long',
  manual: 'neutral',
  liquidation: 'short',
  reconciled: 'neutral',
  // An entry that never filled won nothing and lost nothing.
  cancelled: 'neutral',
  expired: 'neutral',
}

const SORT_VALUES: Sort[] = ['risk', 'pnl', 'new']

// -- derived numbers ---------------------------------------------------------

/** What this position would cost if its stop were hit, from here. */
function riskOnTable(trade: Trade): number {
  return Math.abs(trade.mark - trade.stop) * trade.qty
}

/** How far the mark is from the stop, as a percentage of the mark. */
function stopDistance(trade: Trade): number {
  if (!trade.mark) return 0
  return (Math.abs(trade.mark - trade.stop) / trade.mark) * 100
}

/** How far the mark still is from the entry, for something not yet filled. */
function entryDistance(trade: Trade): number {
  if (!trade.mark) return 0
  return ((trade.entry - trade.mark) / trade.mark) * 100
}

/**
 * How long, in words and in Persian digits.
 *
 * A duration is prose, not a price. The rule this app follows: prices and
 * quantities keep Latin digits, because a trader reads them against the
 * exchange's own screen and pastes them into it; counts, durations and dates
 * take the language's digits, because nobody pastes "five hours".
 */
function age(c: Copy, minutes: number): string {
  if (minutes < 60) return c.tn('trades.age.minutes', minutes)
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return c.tn('trades.age.hours', hours)
  return c.tn('trades.age.days', Math.floor(hours / 24))
}

// ---------------------------------------------------------------------------

export function PositionsScreen() {
  const c = useCopy()
  // Every bucket in one request rather than one per tab: the segmented control
  // shows a count on each, so a per-bucket fetch would need all three anyway --
  // and switching tabs is a CSS flip in this app, not a load.
  const { data, isLoading, isError, error, refetch } = useTrades()
  const prices = usePrices((state) => state.prices)
  const trades = useMemo(() => adaptTrades(data?.items ?? [], prices), [data, prices])
  const [bucket, setBucket] = useState<Bucket>('open')
  const [sort, setSort] = useState<Sort>('risk')
  const [account, setAccount] = useState<string | null>(null)
  const [openTrade, setOpenTrade] = useState<Trade | null>(null)
  // There was a `closed` set here: ids the screen hid the moment the owner
  // tapped close, before anything had been asked of the venue. With the close
  // actually reaching the server, the server's answer is what moves a row
  // between buckets -- and a client-side hide would now race the refetch and
  // blink.
  const toast = useToast()

  const counts = useMemo(
    () => ({
      open: trades.filter((t) => t.bucket === 'open').length,
      pending: trades.filter((t) => t.bucket === 'pending').length,
      closed: trades.filter((t) => t.bucket === 'closed').length,
    }),
    [trades],
  )

  const accounts = useMemo(
    () => [...new Set(trades.filter((t) => t.bucket === bucket).map((t) => t.account))],
    [bucket, trades],
  )

  /** Everything in this bucket, before the account filter narrows it. */
  const bucketRows = useMemo(
    () => trades.filter((trade) => trade.bucket === bucket),
    [bucket, trades],
  )

  const visible = useMemo(() => {
    const rows = bucketRows.filter((trade) => account === null || trade.account === account)
    const ordered = [...rows]
    if (bucket === 'open') {
      if (sort === 'risk') ordered.sort((a, b) => stopDistance(a) - stopDistance(b))
      else if (sort === 'pnl') ordered.sort((a, b) => b.pnl - a.pnl)
      else ordered.sort((a, b) => a.age - b.age)
    } else {
      ordered.sort((a, b) => a.age - b.age)
    }
    return ordered
  }, [bucketRows, bucket, sort, account])

  const open = trades.filter((t) => t.bucket === 'open')
  const totals = useMemo(
    () => ({
      pnl: open.reduce((sum, t) => sum + t.pnl, 0),
      notional: open.reduce((sum, t) => sum + t.mark * t.qty, 0),
      risk: open.reduce((sum, t) => sum + riskOnTable(t), 0),
      unprotected: open.filter((t) => !t.protected).length,
    }),
    [open],
  )

  const sorts = useMemo(
    () => SORT_VALUES.map((value) => ({ value, label: c.t(`trades.sort.${value}`) })),
    [c],
  )

  /**
   * Close part or all of a position -- on the venue, which is new.
   *
   * This was `setClosed(...)` and an undo toast. The row vanished from the
   * list, the toast said it had closed, and **no request was made**: the
   * position stayed open on the exchange, at full size, with its stop where it
   * was. Reopening the Mini App brought it back, which is the only way the
   * owner would ever have found out.
   *
   * Both the endpoint and `useClosePosition` already existed, invalidation and
   * all. Nothing called them. It is the same defect as the arm and the kill
   * switch in phase 7 -- a control that reports success it did not achieve --
   * and it is the worst instance of it, because the owner taps this one when a
   * position is going against them.
   *
   * **No optimistic removal and no undo.** An undo on an order that is already
   * at the venue is a lie in the other direction, and a row hidden before the
   * fill is confirmed hides the one thing worth watching: how much actually
   * closed, and at what price. The row stays, `onSettled` refetches, and the
   * server's answer is what moves it.
   */
  const refresh = useRefreshAll()
  const closePosition = useClosePosition()
  const cancelTrade = useCancelTrade()
  const moveStop = useMoveStop()

  // The server's sentence when there is one. The fallback is about an *action*
  // failing -- `states.errorBody` says "this section did not load", which is
  // what a toast after pressing "move stop to break-even" was reading out.
  const failed = (error: unknown) =>
    toast.error(error instanceof ApiError ? error.message : c.t('states.actionFailed'))

  const close = (trade: Trade, fraction: number) => {
    closePosition.mutate(
      { tradeId: trade.id, percent: String(fraction) },
      {
        onSuccess: () =>
          toast.success(
            fraction === 100
              ? c.t('trades.closedToast', { symbol: trade.symbol })
              : c.t('trades.closedPartToast', { pct: c.n(fraction), symbol: trade.symbol }),
          ),
        // The venue's own sentence. "Reduce-only would not reduce" and "the
        // position is already gone" send the owner to different places.
        onError: failed,
      },
    )
    setOpenTrade(null)
  }

  // A resting entry is cancelled, never "closed": it has no position, and the
  // close endpoint said so by refusing -- which is what this button did.
  const cancel = (trade: Trade) => {
    haptic.confirm()
    cancelTrade.mutate(trade.id, {
      onSuccess: () => toast.success(c.t('trades.cancelledToast', { symbol: trade.symbol })),
      onError: failed,
    })
    setOpenTrade(null)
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
        {/* -- what is actually at stake ---------------------------------- */}
        {/* Collapses rather than vanishing. This panel belongs to the open
            bucket alone, so switching to pending deleted the top third of the
            screen in a single frame and yanked everything below it upward --
            the most abrupt movement anywhere on the tab. */}
        <AnimatePresence initial={false}>
          {bucket === 'open' && counts.open > 0 && (
            <motion.div
              key="at-stake"
              initial={{ opacity: 0, height: 0 }}
              animate={{ opacity: 1, height: 'auto' }}
              exit={{ opacity: 0, height: 0, transition: { duration: 0.16 } }}
              transition={respectMotion(spring.standard)}
              className="overflow-hidden"
            >
              <Section className="pb-3">
                <Card className="p-4">
                  <div className="flex items-start justify-between gap-4">
                    <div>
                      <span className="text-fg-dim text-2xs">{c.t('trades.openPnl')}</span>
                      <Signed value={totals.pnl} className="mt-0.5 block text-xl font-semibold" />
                    </div>
                    <div className="text-end">
                      <span className="text-fg-dim text-2xs">{c.t('trades.notional')}</span>
                      <Money
                        value={totals.notional}
                        className="mt-0.5 block text-base font-medium"
                      />
                    </div>
                  </div>

                  {/* The number the whole risk engine exists to control, and which
                  has never been on a screen until now. */}
                  <div className="border-line mt-3.5 flex items-center justify-between border-t pt-3.5">
                    <div className="min-w-0">
                      <span className="text-fg-dim text-2xs">{c.t('trades.ifAllStopsHit')}</span>
                      <p className="text-fg-faint mt-0.5 text-[10px]">
                        {c.t('trades.ifAllStopsHitHint')}
                      </p>
                    </div>
                    <Money
                      value={-totals.risk}
                      className="text-short shrink-0 text-md font-semibold"
                    />
                  </div>

                  {totals.unprotected > 0 && (
                    <div className="bg-short-wash border-short/20 mt-3 rounded-md border px-3 py-2">
                      <p className="text-short text-2xs leading-relaxed">
                        {c.tn('trades.unprotectedWarn', totals.unprotected)}
                      </p>
                    </div>
                  )}
                </Card>
              </Section>
            </motion.div>
          )}
        </AnimatePresence>

        <Section className="pb-3">
          <Segment
            options={[
              { value: 'open' as const, label: c.t('trades.bucket.open'), badge: counts.open },
              {
                value: 'pending' as const,
                label: c.t('trades.bucket.pending'),
                badge: counts.pending,
              },
              {
                value: 'closed' as const,
                label: c.t('trades.bucket.closed'),
                badge: counts.closed,
              },
            ]}
            value={bucket}
            onChange={(next) => {
              setAccount(null)
              setBucket(next)
            }}
          />
        </Section>

        {/* -- how to read the list ---------------------------------------
            Shown when the *bucket* has something to sort or filter, never when
            the filtered result does. Keying this off `visible` was a trap: filter
            down to one row and the chips disappeared along with the only way to
            un-filter. A control that removes itself is a control the user cannot
            undo. */}
        {(bucketRows.length > 1 || account !== null) && (
          <Section className="pb-3">
            <div className="scroll-x -mx-4 flex gap-2 px-4">
              {bucket === 'open' &&
                sorts.map((option) => (
                  <Chip
                    key={option.value}
                    selected={sort === option.value}
                    onClick={() => setSort(option.value)}
                  >
                    {option.label}
                  </Chip>
                ))}
              {accounts.length > 1 &&
                accounts.map((name) => (
                  <Chip
                    key={name}
                    selected={account === name}
                    onClick={() => setAccount(account === name ? null : name)}
                  >
                    {name}
                  </Chip>
                ))}
            </div>
          </Section>
        )}

        <Section>
          {isError ? (
            // Distinct from "there is nothing here", and the distinction
            // matters more on this screen than anywhere else: an empty list
            // reads as "no open positions", which is a claim about the account
            // rather than about the request.
            <ErrorState
              correlationId={error instanceof ApiError ? error.correlationId : undefined}
              body={error instanceof ApiError ? error.localised : undefined}
              onRetry={() => void refetch()}
            />
          ) : isLoading ? (
            <div className="space-y-2.5" aria-busy>
              {[0, 1, 2].map((i) => (
                <div key={i} className="bg-surface h-28 animate-pulse rounded-2xl" />
              ))}
            </div>
          ) : visible.length === 0 ? (
            <EmptyBucket bucket={bucket} filtered={account !== null} c={c} />
          ) : (
            <div className="space-y-2.5">
              <AnimatePresence initial={false} mode="popLayout">
                {visible.map((trade, index) => (
                  <motion.div
                    key={trade.id}
                    layout
                    initial={{ opacity: 0, y: 8 }}
                    animate={{ opacity: 1, y: 0 }}
                    exit={{ opacity: 0, scale: 0.97, transition: { duration: 0.16 } }}
                    transition={{ ...spring.standard, delay: stagger(index) }}
                  >
                    {trade.bucket === 'open' ? (
                      <OpenCard trade={trade} onOpen={() => setOpenTrade(trade)} c={c} />
                    ) : trade.bucket === 'pending' ? (
                      <PendingCard trade={trade} onOpen={() => setOpenTrade(trade)} c={c} />
                    ) : (
                      <ClosedCard trade={trade} onOpen={() => setOpenTrade(trade)} c={c} />
                    )}
                  </motion.div>
                ))}
              </AnimatePresence>
            </div>
          )}
        </Section>

        <TradeSheet
          c={c}
          trade={openTrade}
          onDismiss={() => setOpenTrade(null)}
          onClose={(fraction) => openTrade && close(openTrade, fraction)}
          onCancel={() => openTrade && cancel(openTrade)}
          onBreakEven={() => {
            // Also wrote nothing. It toasted that the stop had moved to entry
            // while the stop stayed exactly where it was -- on the one control
            // whose entire purpose is to make a position safe.
            //
            // `break_even: true` rather than a price: the server knows the
            // average entry, and a client computing it is computing from a
            // number it was told before the last partial fill changed it.
            const id = openTrade?.id
            if (id === undefined) return
            haptic.confirm()
            moveStop.mutate(
              { tradeId: id, breakEven: true },
              {
                onSuccess: () => toast.success(c.t('trades.sheet.breakEvenDone')),
                onError: (error) =>
                  toast.error(error instanceof ApiError ? error.message : c.t('states.errorBody')),
              },
            )
            setOpenTrade(null)
          }}
        />
      </Screen>
    </PullToRefresh>
  )
}

// ---------------------------------------------------------------------------

/** Symbol, side and the badges every card shares. */
function CardHead({ trade, right, c }: { trade: Trade; right: React.ReactNode; c: Copy }) {
  return (
    <div className="mb-1.5 flex items-center justify-between gap-3">
      {/* Wraps rather than truncating the instrument. English badges run
          wider than Persian ones, and the row was paying for that out of the
          symbol -- a shortened badge is a nuisance, a shortened ticker is a
          different instrument. */}
      <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
        <span className="shrink-0 text-base font-medium">{trade.symbol}</span>
        <Badge tone={trade.side}>{c.t(`enums.side.${trade.side}`)}</Badge>
        {trade.bracket === 'emulated' && <Badge tone="warn">{c.t('trades.botHeld')}</Badge>}
      </span>
      <span className="shrink-0 text-end">{right}</span>
    </div>
  )
}

function OpenCard({ trade, onOpen, c }: { trade: Trade; onOpen: () => void; c: Copy }) {
  const distance = stopDistance(trade)
  // Under two percent of the mark, a stop is one candle away. That is worth
  // saying out loud rather than leaving the owner to divide two numbers.
  const near = distance < 2

  return (
    <Card onClick={onOpen} className="p-3.5">
      <CardHead
        c={c}
        trade={trade}
        right={
          <>
            <Signed value={trade.pnl} className="text-base font-semibold" />
            <span className="block">
              <Signed value={trade.pnlPercent} suffix="%" className="text-2xs" />
            </span>
          </>
        }
      />

      <div className="text-fg-faint mb-3 flex items-center gap-2 text-2xs">
        <span>{trade.account}</span>
        <span>·</span>
        <span>
          <Num value={trade.leverage} suffix="x" still />
        </span>
        <span>·</span>
        <span>{age(c, trade.age)}</span>
        {/* A tiered signal is one trade per entry rung, so two cards can share
            a symbol. Without the rung number the owner cannot tell which entry
            a card is -- and "two DOGE shorts" reads as a bug, not a feature. */}
        {trade.entrySeq > 1 && (
          <>
            <span>·</span>
            <span>{c.t('trades.entryRung', { n: trade.entrySeq })}</span>
          </>
        )}
        {trade.priceSource && (
          <>
            <span>·</span>
            <span>{c.t(`trades.priceSource.${trade.priceSource}`)}</span>
          </>
        )}
        {!trade.protected && (
          <>
            <span>·</span>
            <span className="text-short">{c.t('trades.unprotected')}</span>
          </>
        )}
      </div>

      <PriceTrack
        side={trade.side}
        entry={trade.entry}
        stop={trade.stop}
        mark={trade.mark}
        targets={trade.legs
          .filter((leg) => leg.kind === 'tp')
          .map((leg) => ({
            price: leg.price,
            filled: leg.status === 'filled',
          }))}
      />

      {/* LTR, like the track above it: the stop is drawn at the left end, so
            its label belongs at the left end. Each label goes back to RTL, since
            direction is about placement here and about language there. */}
      <div dir="ltr" className="mt-3 flex items-center justify-between text-[10px]">
        <span dir="rtl" className={cn(near ? 'text-short' : 'text-fg-faint')}>
          <Num value={distance} fraction={1} suffix="%" still className="text-[10px]" />{' '}
          {c.t('trades.toStop')}
        </span>
        <span dir="rtl" className="text-fg-faint">
          {c.t('trades.targetsHit', {
            hit: c.n(trade.legs.filter((l) => l.kind === 'tp' && l.status === 'filled').length),
            total: c.n(trade.legs.filter((l) => l.kind === 'tp').length),
          })}
        </span>
      </div>
    </Card>
  )
}

/**
 * A pending order asks one question -- why has this not started -- and the
 * answer is a distance and a wait. Everything the open card shows about profit
 * would be zero here, and a column of zeros reads as broken rather than as
 * waiting.
 */
function PendingCard({ trade, onOpen, c }: { trade: Trade; onOpen: () => void; c: Copy }) {
  // Which way the price has to move to fill, and by how much. Deliberately not
  // "the price is coming towards entry": that is a claim about *movement*, and a
  // snapshot cannot support it. What a snapshot knows is which side of the entry
  // the market is on, and that is what gets said.
  const away = entryDistance(trade)
  const mustFall = trade.mark > trade.entry
  // No live price for a resting order is the normal case: the socket prices
  // open positions. Without one there is no distance to state, and "the price
  // must rise 0.00%" says the order is about to fill.
  const priced = trade.mark > 0 && trade.entry > 0
  const dash = <span className="text-fg-faint text-sm">—</span>

  return (
    <Card onClick={onOpen} className="p-3.5">
      <CardHead
        c={c}
        trade={trade}
        right={
          <span className="text-fg-dim text-2xs">
            {c.tn('trades.waitingFor', trade.age, { age: age(c, trade.age) })}
          </span>
        }
      />

      <div className="bg-surface-2 mt-2 grid grid-cols-3 gap-px overflow-hidden rounded-sm">
        <Cell
          label={c.t('trades.cell.entry')}
          value={trade.entry > 0 ? trade.entry : undefined}
          node={trade.entry > 0 ? undefined : dash}
        />
        <Cell
          label={
            trade.priceSource
              ? c.t(`trades.priceSource.${trade.priceSource}`)
              : c.t('trades.cell.mark')
          }
          value={trade.mark > 0 ? trade.mark : undefined}
          node={trade.mark > 0 ? undefined : dash}
          live
        />
        <Cell
          label={c.t('trades.cell.distance')}
          node={
            // Neutral, not green. Distance from an unfilled entry is neither
            // good nor bad -- colouring it would tell the owner a story the
            // number does not carry.
            priced ? (
              <Num value={Math.abs(away)} suffix="%" fraction={2} still className="text-sm" />
            ) : (
              dash
            )
          }
        />
      </div>

      {priced && (
        <p className="text-fg-faint mt-2.5 text-[10px] leading-relaxed">
          {c.t(mustFall ? 'trades.mustFall' : 'trades.mustRise', {
            pct: Math.abs(away).toFixed(2),
          })}
        </p>
      )}
    </Card>
  )
}

/**
 * A closed trade asks what happened, and the honest answer has three parts: why
 * it ended, how much it made or lost in units of the risk taken, and how long it
 * took. The R multiple matters more than the dollar figure -- it is the only
 * number that compares a trade to the plan rather than to the account.
 */
function ClosedCard({ trade, onOpen, c }: { trade: Trade; onOpen: () => void; c: Copy }) {
  const exitTone = trade.exit ? EXIT_TONES[trade.exit] : null
  const won = trade.pnl >= 0

  return (
    <Card onClick={onOpen} className="p-3.5">
      <CardHead
        c={c}
        trade={trade}
        right={<Signed value={trade.pnl} className="text-base font-semibold" />}
      />

      <div className="mb-3 flex items-center gap-2">
        {trade.exit && exitTone && <Badge tone={exitTone}>{c.t(`enums.exit.${trade.exit}`)}</Badge>}
        <span className="text-fg-faint text-2xs">{age(c, trade.age)}</span>
        <span className="text-fg-faint text-2xs">·</span>
        <span className="text-fg-faint text-2xs">{trade.account}</span>
      </div>

      {/* R, drawn. A bar from a centre line, one unit of risk per step, so a
          two-R win and a one-R loss are comparable by length. */}
      {trade.rMultiple !== undefined && (
        <div>
          <div className="mb-1.5 flex items-baseline justify-between">
            <span className="text-fg-faint text-[10px]">{c.t('trades.againstRisk')}</span>
            <Signed
              value={trade.rMultiple}
              suffix="R"
              fraction={1}
              className="text-sm font-medium"
            />
          </div>
          <div className="relative h-1.5" dir="ltr">
            <span className="bg-surface-3 absolute inset-0 rounded-full" />
            <span className="bg-line-strong absolute inset-y-0 left-1/2 w-px" />
            <motion.span
              className={cn('absolute inset-y-0 rounded-full', won ? 'bg-long' : 'bg-short')}
              style={won ? { left: '50%' } : { right: '50%' }}
              initial={prefersReducedMotion() ? false : { width: 0 }}
              animate={{
                width: `${Math.min(50, (Math.abs(trade.rMultiple) / 3) * 50)}%`,
              }}
              transition={spring.gentle}
            />
          </div>
        </div>
      )}
    </Card>
  )
}

function Cell({
  label,
  value,
  node,
  live,
}: {
  label: string
  value?: number
  node?: React.ReactNode
  live?: boolean
}) {
  return (
    <div className="bg-surface px-2.5 py-2">
      <div className="text-fg-faint text-[10px]">{label}</div>
      <div className="mt-0.5 text-sm">
        {node ?? <Num value={value} fraction={6} still={!live} />}
      </div>
    </div>
  )
}

function EmptyBucket({ bucket, filtered, c }: { bucket: Bucket; filtered: boolean; c: Copy }) {
  if (filtered) {
    return (
      <EmptyState
        title={c.t('trades.empty.filteredTitle')}
        body={c.t('trades.empty.filteredBody')}
      />
    )
  }
  if (bucket === 'open') {
    return <EmptyState title={c.t('trades.empty.openTitle')} body={c.t('trades.empty.openBody')} />
  }
  if (bucket === 'pending') {
    return (
      <EmptyState title={c.t('trades.empty.pendingTitle')} body={c.t('trades.empty.pendingBody')} />
    )
  }
  return <EmptyState title={c.t('trades.empty.closedTitle')} />
}

// ---------------------------------------------------------------------------

function TradeSheet({
  trade,
  onDismiss,
  onClose,
  onCancel,
  onBreakEven,
  c,
}: {
  trade: Trade | null
  onDismiss: () => void
  onClose: (fraction: number) => void
  onCancel: () => void
  onBreakEven: () => void
  c: Copy
}) {
  const [showRaw, setShowRaw] = useState(false)

  // The list gives a card; the history, the funding and the original message
  // are only on the detail. Fetched when a sheet opens rather than for all
  // fifty rows behind it -- `useTrade` is disabled while `trade` is null.
  const { data: detail, isLoading, isError } = useTrade(trade?.id ?? null)
  const events = useMemo(() => buildTimeline(detail), [detail])

  // Only once the disclosure is open, and only when the trade came from a
  // message at all. A trade opened by hand has no text to show.
  const { data: signal } = useSignal(showRaw ? (detail?.signal_id ?? null) : null)

  const { data: catalogue } = useEnums()

  return (
    <Sheet
      open={Boolean(trade)}
      onClose={onDismiss}
      title={trade?.symbol}
      footer={
        trade && trade.bucket === 'open' ? (
          <div className="flex items-center gap-2">
            <Button size="md" block onClick={() => onClose(25)}>
              {c.n(25)}%
            </Button>
            <Button size="md" block onClick={() => onClose(50)}>
              {c.n(50)}%
            </Button>
            <HoldButton label={c.t('trades.sheet.close')} danger onComplete={() => onClose(100)}>
              <svg viewBox="0 0 24 24" className="size-5" fill="none" stroke="currentColor">
                <path d="M6 6l12 12M18 6L6 18" strokeWidth="2" strokeLinecap="round" />
              </svg>
            </HoldButton>
          </div>
        ) : trade && trade.bucket === 'pending' ? (
          <Button size="md" block variant="destructive" onClick={onCancel}>
            {c.t('trades.sheet.cancelOrder')}
          </Button>
        ) : null
      }
    >
      {trade && (
        <div className="space-y-5">
          <div className="flex items-center justify-between">
            <span className="flex items-center gap-2">
              <Badge tone={trade.side}>{c.t(`enums.sideLong.${trade.side}`)}</Badge>
              <Badge tone="neutral">{trade.account}</Badge>
              {trade.exit && (
                <Badge tone={EXIT_TONES[trade.exit]}>{c.t(`enums.exit.${trade.exit}`)}</Badge>
              )}
            </span>
            {/* A pending order has no P&L, and printing 0.00 for it is the same
                "column of zeros" that made the old pending card read as broken.
                What it has instead is a distance, and the card already says it. */}
            {trade.bucket === 'pending' ? (
              <span className="text-fg-dim text-xs">{c.t('trades.sheet.notFilled')}</span>
            ) : (
              <Signed value={trade.pnl} className="text-lg font-semibold" />
            )}
          </div>

          {!trade.protected && trade.bucket === 'open' && (
            <div className="bg-short-wash border-short/20 rounded-md border px-3 py-2.5">
              <p className="text-short text-xs leading-relaxed">
                {c.t('trades.sheet.unprotected')}
              </p>
            </div>
          )}

          {trade.bucket === 'open' && (
            <div className="bg-surface-2 flex items-center justify-between rounded-md px-3.5 py-3">
              <div className="min-w-0">
                <span className="text-fg-dim text-2xs">{c.t('trades.sheet.ifStopHit')}</span>
                <p className="text-fg-faint mt-0.5 text-[10px]">{c.t('trades.sheet.fromMark')}</p>
              </div>
              <Money
                value={-riskOnTable(trade)}
                className="text-short shrink-0 text-base font-semibold"
              />
            </div>
          )}

          <div className="bg-surface-2 grid grid-cols-2 gap-px overflow-hidden rounded-md">
            <Field
              label={c.t('trades.field.qty')}
              node={<Num value={trade.qty} fraction={6} still />}
            />
            <Field
              label={c.t('trades.field.leverage')}
              node={<Num value={trade.leverage} suffix="x" still />}
            />
            <Field
              label={c.t('trades.field.entry')}
              node={<Num value={trade.entry} fraction={6} still />}
            />
            <Field
              label={
                trade.bucket === 'closed'
                  ? c.t('trades.field.exit')
                  : trade.priceSource
                    ? c.t(`trades.priceSource.${trade.priceSource}`)
                    : c.t('trades.field.now')
              }
              node={<Num value={trade.mark} fraction={6} still={trade.bucket === 'closed'} />}
            />
            <Field
              label={c.t('trades.field.stop')}
              node={<Num value={trade.stop} fraction={6} still />}
            />
            <Field
              label={c.t('trades.field.age')}
              node={<span className="text-sm">{age(c, trade.age)}</span>}
            />
            <Field
              label={c.t('trades.field.fees')}
              node={<Money value={-trade.fees} className="text-sm" />}
            />
            <Field
              label={c.t('trades.field.funding')}
              node={
                // Detail-only. Until it lands, an em-dash rather than a zero:
                // "not loaded yet" and "paid nothing" are different facts.
                detail ? (
                  <Signed value={Number(detail.funding_paid)} className="text-sm" />
                ) : (
                  <span className="text-fg-faint text-sm">—</span>
                )
              }
            />
          </div>

          {/* The stop as its own action, not a form field. It is the second most
              common thing done to an open trade after closing part of it, and it
              is the move that turns a position which can still lose the planned
              amount into one that cannot. */}
          {trade.bucket === 'open' && !trade.trailed && (
            <Button variant="secondary" size="md" block onClick={onBreakEven}>
              {c.t('trades.sheet.breakEven')}
            </Button>
          )}

          <div>
            <h3 className="text-fg-dim mb-2 text-xs font-medium">{c.t('trades.sheet.legs')}</h3>
            <Card>
              {trade.legs.map((leg, index) => {
                // Measured from the live mark, or from the entry while there is
                // none -- a resting order has no mark, and dividing by zero
                // printed "Infinity%" on every rung.
                const base = trade.mark > 0 ? trade.mark : trade.entry
                const away = base > 0 ? ((leg.price - base) / base) * 100 : 0
                return (
                  <Row
                    key={index}
                    label={
                      <span className="flex items-center gap-2">
                        <Dot
                          tone={
                            leg.status === 'filled'
                              ? 'long'
                              : leg.status === 'cancelled'
                                ? 'neutral'
                                : leg.kind === 'sl'
                                  ? 'short'
                                  : 'accent'
                          }
                        />
                        <span className="text-sm">
                          {leg.kind === 'sl'
                            ? c.t('trades.leg.stop')
                            : c.t('trades.leg.target', { n: c.n(leg.index ?? 0) })}
                        </span>
                      </span>
                    }
                    hint={
                      leg.status === 'filled'
                        ? c.t('trades.leg.filled', { share: c.n(leg.share) })
                        : leg.status === 'cancelled'
                          ? c.t('trades.leg.cancelled')
                          : c.t('trades.leg.away', {
                              share: c.n(leg.share),
                              pct: Math.abs(away).toFixed(1),
                            })
                    }
                    value={<Num value={leg.price} fraction={6} still className="text-sm" />}
                  />
                )
              })}
            </Card>
          </div>

          <div>
            <h3 className="text-fg-dim mb-2 text-xs font-medium">{c.t('trades.sheet.timeline')}</h3>
            {isLoading ? (
              <p className="text-fg-faint text-2xs">{c.t('trades.event.loading')}</p>
            ) : isError ? (
              // The card above is still true and still on screen. Losing the
              // history is a missing section, not a failed sheet.
              <p className="text-fg-faint text-2xs">{c.t('states.errorBody')}</p>
            ) : events.length === 0 ? (
              <p className="text-fg-faint text-2xs">{c.t('trades.event.empty')}</p>
            ) : (
              <Timeline events={events} c={c} catalogue={catalogue} />
            )}
          </div>

          <div>
            <button
              type="button"
              onClick={() => {
                haptic.press()
                setShowRaw((value) => !value)
              }}
              className="text-fg-dim flex w-full items-center justify-between text-xs"
            >
              <span>{c.t('trades.sheet.rawMessage')}</span>
              <span className="text-fg-faint">{trade.channel}</span>
            </button>
            <AnimatePresence initial={false}>
              {showRaw && (
                <motion.pre
                  initial={{ height: 0, opacity: 0 }}
                  animate={{ height: 'auto', opacity: 1 }}
                  exit={{
                    height: 0,
                    opacity: 0,
                    transition: { duration: 0.12 },
                  }}
                  transition={spring.standard}
                  dir="auto"
                  className="bg-surface-2 text-fg-dim mt-2 overflow-hidden rounded-sm px-3 py-2.5 text-2xs leading-relaxed whitespace-pre-wrap"
                >
                  {signal?.raw_text ?? c.t('trades.sheet.noRawMessage')}
                </motion.pre>
              )}
            </AnimatePresence>
          </div>

          {detail?.correlation_id ? (
            // The thread that ties this trade to its log lines. Shown in full:
            // a truncated id is one somebody has to come back and ask for.
            <div className="text-fg-faint text-2xs">
              <span className="tnum">corr · {detail.correlation_id}</span>
            </div>
          ) : null}
        </div>
      )}
    </Sheet>
  )
}

function Field({ label, node }: { label: string; node: React.ReactNode }) {
  return (
    <div className="bg-surface px-3 py-2.5">
      <div className="text-fg-faint text-2xs">{label}</div>
      <div className="mt-0.5 text-sm">{node}</div>
    </div>
  )
}

/**
 * The order and fill timeline.
 *
 * A rail with a node per event, because the *sequence* is the information: the
 * question this answers is "in what order did this happen", and a table of rows
 * makes that the reader's job.
 */
/**
 * A row's own figures, in the digits its language counts with.
 *
 * Prices are left exactly as they arrived. The app's rule is that prices and
 * derived ratios keep Latin digits -- a trader reads them against a chart -- and
 * counts, dates and durations take the language's own.
 */
function localiseVars(
  c: Copy,
  vars: Record<string, string | number> | undefined,
): Record<string, string> {
  return Object.fromEntries(
    Object.entries(vars ?? {}).map(([key, value]) => [
      key,
      typeof value === 'number' ? c.n(value) : value,
    ]),
  )
}

function Timeline({
  events,
  c,
  catalogue,
}: {
  events: TimelineEvent[]
  c: Copy
  catalogue: EnumCatalogue | undefined
}) {
  const timeZone = useTimeZone()
  // Today's rows show a clock; anything older shows its date too. A bare
  // "09:14" on a trade that ran for three days says nothing about which day.
  const today = new Date().toDateString()

  return (
    <ol className="relative ps-4">
      <span className="bg-line absolute inset-y-1 start-[3px] w-px" aria-hidden />
      {events.map((event, index) => {
        // The server's vocabulary for the server's enums: an order's purpose and
        // an exit's reason are both drawn from `/meta/enums`, never from a copy
        // of those tables kept here.
        const vars = localiseVars(c, {
          ...event.labelVars,
          ...(event.labelVars?.purpose
            ? {
                purpose: labelFor(
                  catalogue,
                  'order_purpose',
                  String(event.labelVars.purpose),
                  c.lang,
                ),
              }
            : {}),
        })
        const detailValues = localiseVars(c, event.detailVars)
        // Already a sentence in both languages, straight from the server.
        const detailWords = event.detailEnum
          ? labelFor(catalogue, event.detailEnum.table, event.detailEnum.value, c.lang)
          : ''
        const sameDay = new Date(event.at).toDateString() === today

        return (
          <motion.li
            key={`${event.at}-${event.label}-${index}`}
            initial={{ opacity: 0, x: 6 }}
            animate={{ opacity: 1, x: 0 }}
            transition={{ ...spring.standard, delay: stagger(index) }}
            className="relative pb-3.5 last:pb-0"
          >
            <span
              className={cn(
                'absolute -start-4 top-1.5 size-[7px] rounded-full ring-2 ring-[var(--surface-1)]',
                event.tone === 'long'
                  ? 'bg-long'
                  : event.tone === 'short'
                    ? 'bg-short'
                    : 'bg-fg-faint',
              )}
              aria-hidden
            />
            <div className="flex items-baseline justify-between gap-3">
              <span className="text-sm">{c.t(`trades.event.${event.label}`, vars)}</span>
              <span className="text-fg-faint shrink-0 text-2xs">
                {sameDay
                  ? timeOnly(event.at, c.lang, timeZone)
                  : dateTime(event.at, c.lang, timeZone, {
                      dateStyle: 'short',
                      timeStyle: 'short',
                    })}
              </span>
            </div>
            {event.detail || detailWords ? (
              <p className="text-fg-faint mt-0.5 text-2xs">
                {event.detail ? c.t(`trades.event.${event.detail}`, detailValues) : detailWords}
              </p>
            ) : null}
          </motion.li>
        )
      })}
    </ol>
  )
}
