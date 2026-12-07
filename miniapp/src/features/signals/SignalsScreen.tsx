/**
 * The signals tab -- the screen that answers "why didn't it trade?".
 *
 * That is the question the owner asks most often, and the reference project
 * answered it with an English log line that had already scrolled away. Here it
 * gets three levels of answer, and the order matters.
 *
 * **The diagnosis comes first.** The header does not just count refusals -- it
 * groups them by reason and ranks them. "Four of seven were refused, all for the
 * total notional cap" is a *setting to change*; four separate cards each saying
 * they were refused is archaeology. Tapping a reason filters to it. This is the
 * screen's whole reason to exist, so it sits above everything else.
 *
 * **Then the geometry.** Every signal carries its reward-to-risk drawn to scale
 * by `SignalGeometry`, so a bad signal looks bad before a number is read. The
 * owner had to compute that ratio in their head for every message in the old
 * bot; here the eye lands on it first.
 *
 * **Then the detail** -- the per-account outcome, the raw text, the dry run.
 * Outcome is **per account**, because one message can be traded on one and
 * refused on another (different profile, different limits, different
 * environment), and a single verdict would be a lie the owner has to un-pick.
 *
 * The raw text stays folded. It is the only way to tell a parser mistake from a
 * bad signal, and forty of them unfolded is a wall of someone else's formatting.
 */

import { AnimatePresence, motion } from 'motion/react'
import { useCallback, useMemo, useState } from 'react'

import { SignalGeometry, geometryOf } from '@/components/chart/SignalGeometry'
import { Badge, Chip } from '@/components/ui/Badge'
import { Button } from '@/components/ui/Button'
import { Money, Num, Signed } from '@/components/ui/Num'
import { PullToRefresh } from '@/components/ui/PullToRefresh'
import { Segment } from '@/components/ui/Segment'
import { Sheet } from '@/components/ui/Sheet'
import { EmptyState, ErrorState, FlowArt } from '@/components/ui/States'
import { Card, Row, Screen, Section } from '@/components/ui/Surface'
import { useToast } from '@/components/ui/Toast'
import { cn } from '@/design/cn'
import { haptic } from '@/design/haptics'
import { prefersReducedMotion, spring, stagger } from '@/design/motion'
import { type AdaptedSignal, adaptSignals } from '@/features/signals/adapt'
import { ApiError } from '@/shared/api/client'
import { isBotsFault, labelFor, useEnums } from '@/shared/api/enums'
import { useExecuteSignal, useRefreshAll, useSignals } from '@/shared/api/queries'
import { useCopy, type Copy } from '@/shared/i18n/useCopy'

/** Percent of balance risked per trade. The risk profile's value, until 7.4. */
const RISK_SHARE = 1

/** What a signal card renders. Produced by `adapt.ts` from the server's shape. */
type Signal = AdaptedSignal

// ---------------------------------------------------------------------------

function ago(c: Copy, minutes: number): string {
  if (minutes < 60) return c.tn('signals.ago.minutes', minutes)
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return c.tn('signals.ago.hours', hours)
  return c.tn('signals.ago.days', Math.floor(hours / 24))
}

/**
 * Every refusal on a signal, flattened -- one message can be refused twice.
 *
 * Namespaced by which vocabulary the code belongs to, because there are three
 * of them and nothing stops two from choosing the same word. A gate's
 * `no_entries` and the parser's `no_entry` are different facts about different
 * stages, and a tally keyed on the bare string would eventually merge two of
 * them into one wrong count.
 *
 * `reject:` entries are the ones this screen was blind to. A week where the
 * model was unreachable produced forty cards, no refusals to group, and a
 * diagnosis panel that said nothing was wrong.
 */
function refusals(signal: Signal): string[] {
  const found = signal.routing
    .filter((route) => route.outcome === 'denied' && route.reason)
    .map((route) => `deny:${route.reason as string}`)
  if (signal.rejected) found.push(`reject:${signal.rejected}`)
  return found
}

/** Split a namespaced tally key back into the enum it names and its code. */
function partsOf(key: string): { name: 'deny_code' | 'reject_code'; code: string } {
  const [kind, ...rest] = key.split(':')
  return { name: kind === 'reject' ? 'reject_code' : 'deny_code', code: rest.join(':') }
}

export function SignalsScreen() {
  const c = useCopy()
  const refresh = useRefreshAll()
  const retry = useExecuteSignal()
  const [kind, setKind] = useState<'signals' | 'incomplete' | 'all'>('signals')
  const { data, isLoading, isError, error, refetch } = useSignals(kind)
  const SIGNALS = useMemo(() => adaptSignals(data?.items ?? []), [data])
  // The words for a deny code come from the server, in both languages, because
  // the vocabulary lives in Python and a copy in TypeScript is how the two come
  // to disagree. An unknown code renders as itself rather than as a blank.
  const { data: catalogue } = useEnums()
  const denyLabel = useCallback(
    (code: string | undefined) => labelFor(catalogue, 'deny_code', code, c.lang),
    [catalogue, c.lang],
  )
  const routeLabel = useCallback(
    (code: string | undefined) => labelFor(catalogue, 'route_denial', code, c.lang),
    [catalogue, c.lang],
  )
  // The third refusal vocabulary: why there was no signal to route at all.
  // `reject_reason` has been on the wire since the signals endpoint existed and
  // nothing rendered it, so a message the model never read arrived as a card
  // with no numbers -- and the only thing on that card with an opinion was the
  // chart, which said the geometry was invalid.
  const rejectLabel = useCallback(
    (code: string | undefined) => labelFor(catalogue, 'reject_code', code, c.lang),
    [catalogue, c.lang],
  )
  const rejectIsOurs = useCallback(
    (code: string | undefined) => isBotsFault(catalogue, code),
    [catalogue],
  )
  /** The words for one namespaced tally key, from whichever enum it names. */
  const tallyLabel = useCallback(
    (key: string) => {
      const { name, code } = partsOf(key)
      return labelFor(catalogue, name, code, c.lang)
    },
    [catalogue, c.lang],
  )
  const [reason, setReason] = useState<string | null>(null)
  const [channel, setChannel] = useState<string | null>(null)
  const [expanded, setExpanded] = useState<Set<number>>(new Set())
  const [inspecting, setInspecting] = useState<Signal | null>(null)
  const toast = useToast()

  // Every dependency array on this screen said `[]`.
  //
  // `SIGNALS` is recomputed correctly whenever the query answers, and then
  // every value derived from it was pinned to the first render. The list, the
  // counts and the diagnosis therefore showed whatever had arrived before the
  // component first painted and never changed again -- so a signal that landed
  // while the screen was open appeared only after the Mini App was closed and
  // reopened, which remounts it. The header meanwhile said "live, synced just
  // now", and it was telling the truth: the socket was arriving, the query was
  // refetching, and the screen was throwing the result away.
  //
  // Nothing in the front-end gate could have caught it -- tsc, prettier, vitest
  // and a build all pass on a stale dependency array. `eslint.config.mjs` now
  // runs `react-hooks/exhaustive-deps` and nothing else, which is the one rule
  // that sees this class of defect.
  const channels = useMemo(() => [...new Set(SIGNALS.map((s) => s.channel))], [SIGNALS])

  /**
   * Refusals grouped by reason, most common first.
   *
   * This is the diagnosis the screen exists for. A reason with a count is an
   * instruction -- change a setting, add balance, allow a symbol. The same
   * information spread across four cards is a puzzle.
   */
  const diagnosis = useMemo(() => {
    const tally = new Map<string, number>()
    for (const signal of SIGNALS) {
      for (const why of refusals(signal)) tally.set(why, (tally.get(why) ?? 0) + 1)
    }
    return [...tally.entries()].map(([key, n]) => ({ key, n })).sort((a, b) => b.n - a.n)
  }, [SIGNALS])

  const totals = useMemo(() => {
    const traded = SIGNALS.filter((s) => s.routing.some((r) => r.outcome === 'traded')).length
    return { all: SIGNALS.length, traded, denied: SIGNALS.length - traded }
  }, [SIGNALS])

  const visible = useMemo(
    () =>
      SIGNALS.filter(
        (signal) =>
          (channel === null || signal.channel === channel) &&
          (reason === null || refusals(signal).includes(reason)),
      ),
    [SIGNALS, channel, reason],
  )

  const toggle = (id: number) => {
    haptic.press()
    setExpanded((current) => {
      const next = new Set(current)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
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
        <Section className="pb-2">
          <Segment
            options={[
              { value: 'signals', label: c.t('signals.kind.signals') },
              { value: 'incomplete', label: c.t('signals.kind.incomplete') },
              { value: 'all', label: c.t('signals.kind.all') },
            ]}
            value={kind}
            onChange={setKind}
          />
        </Section>

        {/* -- the diagnosis ---------------------------------------------- */}
        <Section className="pb-3">
          <Card className="p-4">
            <div className="flex items-baseline justify-between">
              <span className="text-fg-dim text-xs">{c.t('signals.today')}</span>
              <span className="text-fg-faint text-2xs">{c.tn('signals.analysed', totals.all)}</span>
            </div>

            <div className="mt-2.5 flex items-baseline gap-4">
              <span>
                <span className="text-long tnum text-xl font-semibold">{c.n(totals.traded)}</span>
                <span className="text-fg-dim ms-1.5 text-xs">{c.t('signals.traded')}</span>
              </span>
              <span>
                <span className="text-fg tnum text-xl font-semibold">{c.n(totals.denied)}</span>
                <span className="text-fg-dim ms-1.5 text-xs">{c.t('signals.denied')}</span>
              </span>
            </div>

            {diagnosis.length > 0 && (
              <div className="border-line mt-3.5 border-t pt-3.5">
                <p className="text-fg-dim mb-2.5 text-2xs">{c.t('signals.whyDenied')}</p>
                <div className="space-y-2">
                  {diagnosis.map((entry, index) => (
                    <ReasonRow
                      key={entry.key}
                      label={tallyLabel(entry.key)}
                      n={entry.n}
                      of={diagnosis[0].n}
                      index={index}
                      selected={reason === entry.key}
                      onSelect={() => setReason(reason === entry.key ? null : entry.key)}
                      c={c}
                    />
                  ))}
                </div>
              </div>
            )}
          </Card>
        </Section>

        {/* -- narrowing --------------------------------------------------
            Keyed off the full set and the active filters, never off the result:
            a chip row that disappears when it empties the list takes the only
            way back with it. */}
        {(channels.length > 1 || channel !== null || reason !== null) && (
          <Section className="pb-3">
            <div className="scroll-x -mx-4 flex gap-2 px-4">
              {reason !== null && (
                <Chip selected onClick={() => setReason(null)}>
                  ✕ {reason}
                </Chip>
              )}
              {channels.map((name) => (
                <Chip
                  key={name}
                  selected={channel === name}
                  onClick={() => setChannel(channel === name ? null : name)}
                >
                  {name}
                </Chip>
              ))}
            </div>
          </Section>
        )}

        <Section>
          {isError ? (
            // A failed request must not render as "no signals arrived" -- that
            // is a claim about the channels, and it is the claim somebody would
            // act on by going to look at Telegram.
            <ErrorState
              correlationId={error instanceof ApiError ? error.correlationId : undefined}
              body={error instanceof ApiError ? error.localised : undefined}
              onRetry={() => void refetch()}
            />
          ) : isLoading ? (
            <div className="space-y-2.5" aria-busy>
              {[0, 1, 2].map((i) => (
                <div key={i} className="bg-surface h-32 animate-pulse rounded-2xl" />
              ))}
            </div>
          ) : visible.length === 0 ? (
            channel !== null || reason !== null ? (
              <EmptyState
                title={c.t('signals.empty.filteredTitle')}
                body={c.t('signals.empty.filteredBody')}
                action={{
                  label: c.t('signals.empty.clearFilters'),
                  onPress: () => {
                    setChannel(null)
                    setReason(null)
                  },
                }}
              />
            ) : (
              <EmptyState
                title={c.t('signals.empty.title')}
                body={c.t('signals.empty.body')}
                art={<FlowArt />}
              />
            )
          ) : (
            <div className="space-y-2.5">
              <AnimatePresence initial={false} mode="popLayout">
                {visible.map((signal, index) => (
                  <motion.div
                    key={signal.id}
                    layout
                    initial={{ opacity: 0, y: 8 }}
                    animate={{ opacity: 1, y: 0 }}
                    exit={{ opacity: 0, scale: 0.97, transition: { duration: 0.16 } }}
                    transition={{ ...spring.standard, delay: stagger(index) }}
                  >
                    <SignalCard
                      signal={signal}
                      expanded={expanded.has(signal.id)}
                      onToggleRaw={() => toggle(signal.id)}
                      onSimulate={() => setInspecting(signal)}
                      onRetry={() =>
                        retry.mutate(signal.id, {
                          onSuccess: (result) =>
                            result.outcomes.length
                              ? toast.success(c.t('signals.retried'))
                              : toast.error(c.t('signals.retriedNothing')),
                          onError: (error) =>
                            toast.error(
                              error instanceof ApiError ? error.message : c.t('states.errorBody'),
                            ),
                        })
                      }
                      denyLabel={denyLabel}
                      routeLabel={routeLabel}
                      rejectLabel={rejectLabel}
                      rejectIsOurs={rejectIsOurs}
                      c={c}
                    />
                  </motion.div>
                ))}
              </AnimatePresence>
            </div>
          )}
        </Section>

        <SimulateSheet signal={inspecting} onClose={() => setInspecting(null)} />
      </Screen>
    </PullToRefresh>
  )
}

// ---------------------------------------------------------------------------

/** One refusal reason, its count, and a bar to compare it against the others. */
function ReasonRow({
  label,
  n,
  of,
  index,
  selected,
  onSelect,
  c,
}: {
  label: string
  n: number
  of: number
  index: number
  selected: boolean
  onSelect: () => void
  c: Copy
}) {
  return (
    <button
      type="button"
      onClick={() => {
        haptic.select()
        onSelect()
      }}
      className="block w-full text-start"
    >
      <div className="mb-1 flex items-baseline justify-between gap-3">
        <span className={cn('min-w-0 truncate text-2xs', selected ? 'text-accent' : 'text-fg')}>
          {label}
        </span>
        <span className="text-fg-faint tnum shrink-0 text-2xs">{c.n(n)}</span>
      </div>
      <div className="bg-surface-3 h-1 w-full overflow-hidden rounded-full" dir="ltr">
        <motion.span
          className={cn('block h-full rounded-full', selected ? 'bg-accent' : 'bg-fg-faint')}
          initial={prefersReducedMotion() ? false : { width: 0 }}
          animate={{ width: `${(n / of) * 100}%` }}
          transition={{ ...spring.standard, delay: stagger(index) }}
        />
      </div>
    </button>
  )
}

function SignalCard({
  signal,
  expanded,
  onToggleRaw,
  onSimulate,
  onRetry,
  denyLabel,
  routeLabel,
  rejectLabel,
  rejectIsOurs,
  c,
}: {
  signal: Signal
  expanded: boolean
  onToggleRaw: () => void
  onSimulate: () => void
  /** Ask the bot to try this signal again, once its cause has been fixed. */
  onRetry: () => void
  /** Resolves a deny code to the server's sentence for it, in this language. */
  denyLabel: (code: string | undefined) => string
  /** The same, for the reason a signal reached no account at all. */
  routeLabel: (code: string | undefined) => string
  /** The same, for the reason a message never became a signal. */
  rejectLabel: (code: string | undefined) => string
  /** Whether that reason was the bot's -- the model, not the message. */
  rejectIsOurs: (code: string | undefined) => boolean
  c: Copy
}) {
  const geometry = geometryOf({
    side: signal.side,
    entry: signal.entries[0],
    stop: signal.stop,
    targets: signal.targets,
  })
  const traded = signal.routing.some((route) => route.outcome === 'traded')

  return (
    <Card className="p-3.5">
      <div className="mb-2.5 flex items-start justify-between gap-3">
        <div className="min-w-0">
          {/* Wraps, and the symbol never gives ground. English badges are wider
              than Persian ones -- "Refused" against "رد شد" -- and the row was
              paying for that out of the one thing on the card that must not be
              abbreviated: DOGE/USDT was arriving as "DOGE/U…". A truncated
              badge is a nuisance; a truncated instrument is a different
              instrument. */}
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <span className="shrink-0 text-base font-medium">{signal.symbol}</span>
            <Badge tone={signal.side}>{c.t(`enums.side.${signal.side}`)}</Badge>
            {signal.leverage !== undefined && (
              <Badge tone="neutral">
                {c.t('signals.signalLeverage', { leverage: signal.leverage })}
              </Badge>
            )}
            {/* Three states, not two. `!traded` used to mean "refused", which
                swept up every signal that reached no account at all -- and
                those have no outcome row, so the card said "refused" and had no
                reason to show underneath it. "Refused" is a decision some
                account made; "went nowhere" is the settings, and they send the
                owner to different screens. */}
            {signal.rejected ? (
              // Four states now. "Refused" and "went nowhere" both imply a
              // signal that existed and was turned away somewhere; a message
              // the parser rejected never became one, and calling that refused
              // sends the owner to the gates to look for a rule that is not
              // there.
              <Badge tone={rejectIsOurs(signal.rejected) ? 'warn' : 'neutral'}>
                {/* Two different facts, two different words. "Never read" is
                    true only of the bot's own half -- a message whose stop is
                    on the wrong side *was* read, correctly, and refused on what
                    it said. Calling that one unread would send the owner to the
                    Models screen to fix a signal. */}
                {c.t(rejectIsOurs(signal.rejected) ? 'signals.notRead' : 'signals.notTradable')}
              </Badge>
            ) : signal.routing.length === 0 ? (
              <Badge tone="warn">{c.t('signals.unrouted')}</Badge>
            ) : (
              // Refused only when every account refused. A resting entry or one
              // that ended unfilled is not a refusal, and its own row says which.
              !traded &&
              signal.routing.every((route) => route.outcome === 'denied') && (
                <Badge tone="neutral">{c.t('signals.denied')}</Badge>
              )
            )}
          </div>
          <p className="text-fg-faint mt-0.5 text-2xs">
            {signal.channel} · {ago(c, signal.ago)}
          </p>
        </div>
        <div className="flex shrink-0 items-center gap-1.5">
          <Badge tone="neutral">{c.t(`enums.parser.${signal.parser}`)}</Badge>
          <ConfidenceRing value={signal.confidence} c={c} />
        </div>
      </div>

      {/* Reward against risk, to scale. The entry's position along the bar *is*
          the ratio, so a bad signal looks bad before a number is read.

          Not drawn at all when the parse was refused. There are no numbers on a
          signal that was never read, and a chart handed three zeroes concludes
          the geometry is invalid -- which is how a model outage came to render
          as "your signal is malformed" on every card. The reason goes here
          instead, which is what the owner opened this screen to find. */}
      {signal.rejected ? (
        <div
          className={cn(
            'rounded-sm px-2.5 py-2 text-[11px] leading-relaxed',
            rejectIsOurs(signal.rejected) ? 'bg-warn/[0.08] text-warn' : 'bg-surface-3 text-fg-dim',
          )}
        >
          {rejectLabel(signal.rejected)}
          {rejectIsOurs(signal.rejected) && (
            <p className="text-fg-faint mt-1 text-2xs">{c.t('signals.notReadHint')}</p>
          )}
        </div>
      ) : signal.entryType === 'market' && signal.entries.length === 0 ? (
        <div className="bg-accent-wash text-accent rounded-sm px-2.5 py-2 text-[11px] leading-relaxed">
          {c.t('signals.marketEntry')}
        </div>
      ) : (
        <SignalGeometry
          side={signal.side}
          entry={signal.entries[0]}
          stop={signal.stop}
          targets={signal.targets}
        />
      )}

      {!signal.rejected && geometry.valid && (
        <div dir="ltr" className="mt-2.5 flex items-center justify-between text-[10px]">
          <span dir={c.textDir} className="text-short">
            <Num value={geometry.risk} fraction={1} suffix="%" still className="text-[10px]" />{' '}
            {c.t('signals.risk')}
          </span>
          <span dir={c.textDir} className="text-fg-dim">
            {c.t('signals.rewardToRisk')}{' '}
            <span className={cn('font-medium', geometry.ratio >= 2 ? 'text-long' : 'text-warn')}>
              {/* Latin, and the ":1" too. A reward-to-risk is a derived analytical
                  figure like the profit factor on the reports tab, not prose --
                  and "1.3:۱" with one digit from each system reads as a typo. */}
              <Num value={geometry.ratio} fraction={1} suffix=":1" still className="text-[10px]" />
            </span>
          </span>
          <span dir={c.textDir} className="text-long">
            <Num value={geometry.reward} fraction={1} suffix="%" still className="text-[10px]" />{' '}
            {c.t('signals.reward')}
          </span>
        </div>
      )}

      {/* One row per account. The same message can trade on one and be refused
          on another, and one verdict for both would be a lie.

          Hidden entirely for a message that was never read: it has no accounts
          to report on, and an empty bordered strip reads as a section that
          failed to load. */}
      <div
        className={cn(
          'border-line mt-3 space-y-1.5 border-t pt-3',
          signal.rejected && signal.routing.length === 0 && 'hidden',
        )}
      >
        {/* Nothing was attempted, so there is no per-account row to draw. The
            reason the router recorded goes here instead -- it names the switch
            to throw rather than saying "no route", which is true and useless. */}
        {signal.routing.length === 0 && !signal.rejected && (
          <p className="text-warn bg-warn/[0.06] rounded-sm px-2.5 py-1.5 text-2xs leading-relaxed">
            {signal.unrouted ? routeLabel(signal.unrouted) : c.t('signals.notActedOn')}
          </p>
        )}
        {signal.routing.map((route) => (
          <div key={route.account} className="flex items-start justify-between gap-3">
            <span className="text-fg-dim shrink-0 text-2xs">{route.account}</span>
            <div className="min-w-0 text-end">
              <Badge tone={route.outcome === 'traded' ? 'long' : 'neutral'}>
                {c.t(`signals.${route.outcome}`)}
              </Badge>
              {route.size ? (
                <p className="text-fg-faint mt-0.5 text-2xs">
                  {/* What was placed. Latin digits, like every other price and
                      quantity in this app -- these are read against a chart. */}
                  {c.t('signals.filled', { qty: route.size, entry: route.entry ?? '—' })}
                </p>
              ) : null}
              {route.leverage !== undefined ? (
                <p className="text-fg-faint mt-0.5 text-2xs">
                  {c.t('signals.appliedLeverage', { leverage: route.leverage })}
                </p>
              ) : null}
              {route.reason ? (
                <p className="text-fg-faint mt-0.5 text-2xs">
                  {route.explanation ?? denyLabel(route.reason)}
                </p>
              ) : null}
              {route.limit ? (
                <p className="text-fg-faint text-2xs">
                  {/* How far off it was. "The cap is reached" and "950 of 1000"
                      send the owner to different actions -- raise the cap, or
                      close something first. */}
                  {c.t('signals.capDetail', {
                    used: c.n(route.limit.used),
                    cap: c.n(route.limit.cap),
                  })}
                </p>
              ) : null}
            </div>
          </div>
        ))}
      </div>

      <div className="border-line mt-3 flex items-center gap-1 border-t pt-2">
        <Button size="sm" variant="ghost" onClick={onToggleRaw}>
          {c.t(expanded ? 'signals.hideRaw' : 'signals.showRaw')}
        </Button>
        {/* A dry run needs numbers. Offering it on a message that was never
            read leads to a sheet whose only content is that there is nothing to
            simulate. */}
        {!signal.rejected && geometry.valid && (
          <Button size="sm" variant="ghost" onClick={onSimulate}>
            {c.t('signals.simulate')}
          </Button>
        )}
        {/* Only where it can do something: the signal was read, and it reached
            no account. The worker gives up after fifteen minutes, and every
            reason on this card is one the owner fixes elsewhere and comes
            back -- usually later than that. */}
        {!signal.rejected && signal.routing.length === 0 && (
          <Button size="sm" variant="ghost" onClick={onRetry}>
            {c.t('signals.retry')}
          </Button>
        )}
      </div>

      <AnimatePresence initial={false}>
        {expanded && (
          <motion.pre
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: 'auto', opacity: 1 }}
            exit={{ height: 0, opacity: 0, transition: { duration: 0.12 } }}
            transition={spring.standard}
            dir="auto"
            className="bg-surface-2 text-fg-dim mt-2 overflow-hidden rounded-sm px-3 py-2.5 text-2xs leading-relaxed whitespace-pre-wrap"
          >
            {signal.raw}
          </motion.pre>
        )}
      </AnimatePresence>
    </Card>
  )
}

/**
 * How sure the parser was, as a ring rather than a percentage.
 *
 * A number invites comparison it cannot support -- 0.81 against 0.74 means very
 * little. A ring says "mostly full" at a glance and stops there, which is the
 * precision the value actually has.
 */
function ConfidenceRing({ value, c }: { value: number; c: Copy }) {
  const circumference = 2 * Math.PI * 7
  return (
    <svg
      width="18"
      height="18"
      viewBox="0 0 18 18"
      aria-label={c.t('signals.confidenceAria', { pct: c.n(Math.round(value * 100)) })}
    >
      <circle cx="9" cy="9" r="7" fill="none" stroke="var(--line-strong)" strokeWidth="2" />
      <motion.circle
        cx="9"
        cy="9"
        r="7"
        fill="none"
        stroke={value > 0.9 ? 'var(--long)' : value > 0.75 ? 'var(--accent)' : 'var(--warn)'}
        strokeWidth="2"
        strokeLinecap="round"
        strokeDasharray={circumference}
        transform="rotate(-90 9 9)"
        initial={{ strokeDashoffset: circumference }}
        animate={{ strokeDashoffset: circumference * (1 - value) }}
        transition={spring.gentle}
      />
    </svg>
  )
}

/**
 * "What would this do?" -- a dry run against the live market rules.
 *
 * The most useful screen in the app before anything is switched on, and the same
 * computation `scripts/simulate_signal.py` performs. Nothing is placed.
 *
 * The numbers here are derived from the signal rather than hardcoded, so the
 * sheet stays honest when the fixtures change -- and so 7.4 can replace the
 * arithmetic with the server's answer without the layout moving.
 */
function SimulateSheet({ signal, onClose }: { signal: Signal | null; onClose: () => void }) {
  const c = useCopy()
  const plan = useMemo(() => {
    if (!signal) return null
    const geometry = geometryOf({
      side: signal.side,
      entry: signal.entries[0],
      stop: signal.stop,
      targets: signal.targets,
    })
    if (!geometry.valid) return null
    // One percent of a 12,480 balance, sized off the stop distance -- the
    // `percent_balance` mode, which is the profile's default.
    const balance = 12480
    const risk = balance * (RISK_SHARE / 100)
    const qty = risk / Math.abs(signal.entries[0] - signal.stop)
    const notional = qty * signal.entries[0]
    // Once an outcome exists, this is the exact value the planner sent to the
    // venue after the profile and market ceilings. Falling back to the message
    // is only for a signal that has not reached an account yet.
    const leverage =
      signal.routing.find((route) => route.leverage !== undefined)?.leverage ?? signal.leverage ?? 5
    return {
      geometry,
      risk,
      qty,
      notional,
      margin: notional / leverage,
      leverage,
      reward: risk * geometry.ratio,
    }
  }, [signal])

  return (
    <Sheet open={Boolean(signal)} onClose={onClose} title={c.t('signals.sheet.title')}>
      {signal && plan ? (
        <div className="space-y-4">
          <p className="text-fg-dim text-xs leading-relaxed">{c.t('signals.sheet.intro')}</p>

          <div className="bg-surface-2 flex items-center justify-between rounded-md px-3.5 py-3">
            <div className="min-w-0">
              <span className="text-fg-dim text-2xs">{c.t('signals.sheet.riskAgainstReward')}</span>
              <p className="text-fg-faint mt-0.5 text-[10px]">
                {c.t('signals.sheet.toFirstTarget')}
              </p>
            </div>
            <div className="flex shrink-0 items-baseline gap-2">
              <Money value={-plan.risk} className="text-short text-sm" />
              <span className="text-fg-faint text-2xs">→</span>
              <Signed value={plan.reward} className="text-base font-semibold" />
            </div>
          </div>

          <Card>
            <Row
              label={c.t('signals.sheet.qty')}
              value={<Num value={plan.qty} fraction={6} still />}
            />
            <Row
              label={c.t('signals.sheet.notional')}
              value={<Num value={plan.notional} fraction={2} still />}
              hint="USDT"
            />
            <Row
              label={c.t('signals.sheet.margin')}
              value={<Num value={plan.margin} fraction={2} still />}
              hint={c.tn('signals.sheet.leverageHint', plan.leverage)}
            />
            <Row
              label={c.t('signals.sheet.riskToStop')}
              value={<Num value={plan.risk} fraction={2} still />}
              hint={c.tn('signals.sheet.riskShareHint', RISK_SHARE)}
            />
            <Row
              label={c.t('signals.sheet.stopDistance')}
              value={<Num value={plan.geometry.risk} fraction={2} suffix="%" still />}
            />
          </Card>

          <div className="bg-surface-2 rounded-md px-3 py-2.5">
            <p className="text-fg-dim text-2xs leading-relaxed">{c.t('signals.sheet.rounding')}</p>
          </div>
        </div>
      ) : signal ? (
        <p className="text-short text-sm leading-relaxed">{c.t('signals.sheet.invalid')}</p>
      ) : null}
    </Sheet>
  )
}
