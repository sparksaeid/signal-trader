/**
 * Every server read, as a hook.
 *
 * **One place that knows the paths.** A screen asks for `useSystemState()`, not
 * for `/api/v1/system/state`, so renaming an endpoint is one edit here rather
 * than a search across five tabs.
 *
 * **Stale times are per resource, not global.** The dashboard is a live screen
 * and goes stale in seconds; the enum catalogue is a Python literal that cannot
 * change without a deploy and is good until one. A single default would make
 * one of those wrong -- either refetching a static table every ten seconds, or
 * showing a closed position as open.
 *
 * **Mutations invalidate rather than patch.** The optimistic update paints the
 * change immediately; the invalidation asks the server what actually happened.
 * A client that only patched its own cache would drift from the venue, and the
 * venue is the authority on every number here.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, getReady } from '@/shared/api/client'
import type {
  Account,
  AccountCreate,
  AdminUser,
  CredentialVerdict,
  Channel,
  Dialog,
  LlmCheckResult,
  LlmProvider,
  LlmProviderCreate,
  LlmProviderPatch,
  LoginStarted,
  LoginVerified,
  Me,
  NotificationPrefs,
  OwnerDefaults,
  Page,
  Report,
  RiskProfile,
  RiskProfilePatch,
  RiskTemplate,
  Route,
  SignalSummary,
  SubscriptionState,
  SubscriptionPlan,
  SystemState,
  TelegramSession,
  TradeDetail,
  TradeSummary,
  VenueList,
} from '@/shared/api/types'

export const keys = {
  system: ['system', 'state'] as const,
  trades: (bucket?: string) => ['trades', bucket ?? 'all'] as const,
  trade: (id: number) => ['trades', id] as const,
  signals: ['signals'] as const,
  signal: (id: number) => ['signals', id] as const,
  dialogs: ['dialogs'] as const,
  venues: ['meta', 'venues'] as const,
  accounts: ['accounts'] as const,
  channels: ['channels'] as const,
  routes: ['routes'] as const,
  profiles: ['risk-profiles'] as const,
  riskTemplates: ['meta', 'risk-templates'] as const,
  ready: ['health', 'ready'] as const,
  notifications: ['notifications'] as const,
  defaults: ['defaults'] as const,
  llm: ['llm-providers'] as const,
  report: (range: string) => ['reports', range] as const,
}

// ------------------------------------------------------------------- reads

/** The dashboard. Short stale time: this is the screen about right now. */
export function useSystemState() {
  return useQuery({
    queryKey: keys.system,
    queryFn: () => api<SystemState>('/api/v1/system/state'),
    staleTime: 5_000,
  })
}

/**
 * The owner's timezone, which is the only one any date on screen is in.
 *
 * A trade's "today" is the owner's day -- the server draws every daily boundary
 * in it, and a phone travelling through another zone must not renumber history.
 * Falls back to the device's zone only until `/system/state` has answered, so a
 * first paint shows a plausible clock rather than a dash.
 */
export function useTimeZone(): string {
  const { data } = useSystemState()
  return data?.timezone ?? Intl.DateTimeFormat().resolvedOptions().timeZone
}

export function useTrades(bucket?: 'open' | 'pending' | 'closed') {
  const query = bucket ? `?bucket=${bucket}` : ''
  return useQuery({
    queryKey: keys.trades(bucket),
    queryFn: () => api<Page<TradeSummary>>(`/api/v1/trades${query}`),
    staleTime: 5_000,
  })
}

export function useTrade(id: number | null) {
  return useQuery({
    queryKey: keys.trade(id ?? 0),
    queryFn: () => api<TradeDetail>(`/api/v1/trades/${id}`),
    enabled: id !== null,
  })
}

/**
 * One signal, fetched only when something asks for it.
 *
 * The trade sheet's raw message is behind a disclosure, and this is what makes
 * that cheap: the text stays out of `/trades` entirely, so the positions tab --
 * which never shows a message -- never pays for fifty of them. `enabled` keeps
 * the request from firing until the disclosure is actually opened.
 */
export function useSignal(id: number | null) {
  return useQuery({
    queryKey: keys.signal(id ?? 0),
    queryFn: () => api<SignalSummary>(`/api/v1/signals/${id}`),
    enabled: id !== null,
    // A message never changes after it is parsed.
    staleTime: Infinity,
  })
}

export type SignalFeedKind = 'signals' | 'incomplete' | 'all'

export function useSignals(kind: SignalFeedKind = 'signals') {
  return useQuery({
    // The default key stays exactly `keys.signals`, so cached pages and the
    // existing fixtures keep working; the other feeds are separate entries.
    queryKey: kind === 'signals' ? keys.signals : [...keys.signals, kind],
    queryFn: () => api<Page<SignalSummary>>(`/api/v1/signals?kind=${kind}`),
    staleTime: 10_000,
  })
}

export function useAccounts() {
  return useQuery({
    queryKey: keys.accounts,
    queryFn: () => api<Account[]>('/api/v1/accounts'),
    staleTime: 30_000,
  })
}

export function useChannels() {
  return useQuery({
    queryKey: keys.channels,
    queryFn: () => api<Channel[]>('/api/v1/channels'),
    staleTime: 30_000,
  })
}

export function useRoutes() {
  return useQuery({
    queryKey: keys.routes,
    queryFn: () => api<Route[]>('/api/v1/routes'),
    staleTime: 30_000,
  })
}

/**
 * The risk profiles. The default is first, and it is the one the sheet edits.
 *
 * Every unrouted signal is sized against the default, so it is the profile the
 * owner reads most and the only one the Mini App offers to change today.
 */
/**
 * The readiness probe, for the settings panel that reports it.
 *
 * `getReady` needs no session -- it is the same endpoint a monitor hits -- and
 * it answers 503 with a body rather than an error when something is missing,
 * which is the case this panel exists to render.
 */
export function useReady() {
  return useQuery({
    queryKey: keys.ready,
    queryFn: getReady,
    staleTime: 15_000,
  })
}

export function useRiskProfiles() {
  return useQuery({
    queryKey: keys.profiles,
    queryFn: () => api<RiskProfile[]>('/api/v1/risk-profiles'),
    staleTime: 30_000,
  })
}

/**
 * The starter postures, for the button that fills the gates form.
 *
 * Python literals behind an `ETag`, exactly like `/meta/enums`, so they are
 * cached for the life of the tab: they cannot change without a deploy, and a
 * deploy reloads the app.
 *
 * Applying one writes nothing. It fills the form; the owner edits whatever they
 * like; the save is the ordinary `PATCH` it always was.
 */
export function useRiskTemplates() {
  return useQuery({
    queryKey: keys.riskTemplates,
    queryFn: () => api<{ templates: RiskTemplate[] }>('/api/v1/meta/risk-templates'),
    staleTime: Infinity,
    gcTime: Infinity,
  })
}

/**
 * Change the rules a signal is sized and refused by.
 *
 * The gates sheet used to hold its own defaults and pop a "saved" toast on a
 * button that wrote nothing. This is what that button should always have been
 * calling -- and the toast now waits on the mutation rather than the click.
 */
export function useUpdateRiskProfile() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ profileId, patch }: { profileId: number; patch: RiskProfilePatch }) =>
      api<RiskProfile>(`/api/v1/risk-profiles/${profileId}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(patch),
      }),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: keys.profiles })
      // A tightened gate changes what the readiness panel says about limits.
      void client.invalidateQueries({ queryKey: keys.system })
    },
  })
}

/** Which notifications are switched off, and which may be. */
export function useNotificationPrefs() {
  return useQuery({
    queryKey: keys.notifications,
    queryFn: () => api<NotificationPrefs>('/api/v1/notifications'),
    staleTime: 60_000,
  })
}

/**
 * Replace the muted set.
 *
 * A whole list rather than one flag at a time: the sheet is a page of switches
 * and a per-kind endpoint would mean the client diffing its own state into N
 * requests that can half-fail, leaving the screen disagreeing with the server.
 */
export function useSetNotificationPrefs() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (muted: string[]) =>
      api<NotificationPrefs>('/api/v1/notifications', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ muted }),
      }),
    onSuccess: (fresh) => client.setQueryData(keys.notifications, fresh),
  })
}

/**
 * What the owner's Telegram account can read.
 *
 * Not cached for long and not fetched until the picker opens: it costs a round
 * trip to Telegram, and the answer changes whenever they join or leave a
 * channel -- which is exactly what they will have just done if they are
 * reopening this screen.
 */
export function useDialogs(enabled: boolean) {
  return useQuery({
    queryKey: keys.dialogs,
    queryFn: () => api<Dialog[]>('/api/v1/dialogs'),
    enabled,
    staleTime: 0,
    gcTime: 0,
    retry: false,
  })
}

/** The venues and the credential fields each one wants. Python literals. */
export function useVenues() {
  return useQuery({
    queryKey: keys.venues,
    queryFn: () => api<VenueList>('/api/v1/meta/venues'),
    staleTime: Infinity,
    gcTime: Infinity,
  })
}

export function useAddChannel() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (body: { tg_chat_id: number; mode?: string | null }) =>
      api<Channel>('/api/v1/channels', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      }),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: keys.channels })
      void client.invalidateQueries({ queryKey: keys.dialogs })
      // A newly watched channel changes the readiness panel and the counts.
      void client.invalidateQueries({ queryKey: keys.system })
    },
  })
}

/**
 * Change one channel.
 *
 * `mode: null` is meaningful -- it hands the decision back to the owner's
 * default -- so it is sent rather than filtered out as "unset", which is the
 * same rule the server applies with `exclude_unset`.
 */
export function useUpdateChannel() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ channelId, patch }: { channelId: number; patch: Record<string, unknown> }) =>
      api<Channel>(`/api/v1/channels/${channelId}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(patch),
      }),

    /**
     * Move the control now, reconcile with the server after.
     *
     * **The mode chips did not move until the sheet was closed and reopened.**
     * The sheet renders from the cached channel list, so tapping a chip fired
     * the PATCH and then waited: for the request, for the invalidation, for the
     * refetch, and only then did the selected chip change colour. On a phone
     * over a home connection that is most of a second of a control that looks
     * broken -- and the owner's instinct is to tap it again, which sends the
     * same change twice.
     *
     * So the cache is written first and rolled back if the server refuses. The
     * server is still the authority: `onSettled` refetches either way, so an
     * optimistic value that turns out wrong survives only until the round trip
     * finishes.
     */
    onMutate: async ({ channelId, patch }) => {
      // Otherwise a refetch already in flight lands after this write and undoes
      // it -- the same stale answer, arriving a moment later.
      await client.cancelQueries({ queryKey: keys.channels })
      const previous = client.getQueryData<Channel[]>(keys.channels)
      client.setQueryData<Channel[]>(keys.channels, (rows) =>
        rows?.map((row) => (row.channel_id === channelId ? { ...row, ...patch } : row)),
      )
      return { previous }
    },
    onError: (_error, _variables, context) => {
      if (context?.previous) client.setQueryData(keys.channels, context.previous)
    },
    onSettled: () => {
      void client.invalidateQueries({ queryKey: keys.channels })
      void client.invalidateQueries({ queryKey: keys.routes })
      void client.invalidateQueries({ queryKey: keys.system })
    },
  })
}

/**
 * What a newly-added channel inherits.
 *
 * Settings, not state: it changes when the owner changes it, so it is allowed
 * to sit in the cache rather than being refetched behind every screen.
 */
export function useDefaults() {
  return useQuery({
    queryKey: keys.defaults,
    queryFn: () => api<OwnerDefaults>('/api/v1/defaults'),
    staleTime: 60_000,
  })
}

export function useUpdateDefaults() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (patch: Partial<OwnerDefaults>) =>
      api<OwnerDefaults>('/api/v1/defaults', {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(patch),
      }),
    // Same reasoning as the channel patch: the control has to move on the tap,
    // not a round trip later.
    onMutate: async (patch) => {
      await client.cancelQueries({ queryKey: keys.defaults })
      const previous = client.getQueryData<OwnerDefaults>(keys.defaults)
      if (previous) client.setQueryData<OwnerDefaults>(keys.defaults, { ...previous, ...patch })
      return { previous }
    },
    onError: (_error, _patch, context) => {
      if (context?.previous) client.setQueryData(keys.defaults, context.previous)
    },
    onSettled: () => {
      void client.invalidateQueries({ queryKey: keys.defaults })
      // Every channel that never overrode the field just resolved differently.
      void client.invalidateQueries({ queryKey: keys.channels })
      // And so did the counts the dashboard draws from them -- "how many
      // channels reach a live account" is the sentence the settings screen
      // leads with, and it was answered from before the change.
      void client.invalidateQueries({ queryKey: keys.system })
      void client.invalidateQueries({ queryKey: keys.routes })
    },
  })
}

/**
 * Give a channel its own rules, cloned from the ones it follows now.
 *
 * Cloned rather than blank, so "use separate settings" does not silently change
 * every rule at once -- the owner edits from where they already were.
 */
export function useDetachChannelRules() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (channelId: number) =>
      api<RiskProfile>(`/api/v1/channels/${channelId}/risk-profile`, { method: 'POST' }),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: keys.channels })
      void client.invalidateQueries({ queryKey: keys.profiles })
    },
  })
}

/**
 * Stop watching a channel, and forget it.
 *
 * The row goes, and with it its routes and the log of messages it sent.
 * **Trades opened from it stay** -- `trade.channel_id` is `ON DELETE SET NULL`,
 * so a position already open goes on being managed and simply stops naming
 * where it came from. That is the server's design and the confirmation text
 * says it out loud, because "delete" next to a list of trades is a word people
 * are right to be careful about.
 */
export function useDeleteChannel() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (channelId: number) =>
      api<void>(`/api/v1/channels/${channelId}`, { method: 'DELETE' }),
    onMutate: async (channelId) => {
      await client.cancelQueries({ queryKey: keys.channels })
      const previous = client.getQueryData<Channel[]>(keys.channels)
      client.setQueryData<Channel[]>(keys.channels, (rows) =>
        rows?.filter((row) => row.channel_id !== channelId),
      )
      return { previous }
    },
    onError: (_error, _channelId, context) => {
      if (context?.previous) client.setQueryData(keys.channels, context.previous)
    },
    onSettled: () => {
      void client.invalidateQueries({ queryKey: keys.channels })
      void client.invalidateQueries({ queryKey: keys.routes })
      // The picker shows "already added" per dialog, and one of them just
      // stopped being true.
      void client.invalidateQueries({ queryKey: keys.dialogs })
      void client.invalidateQueries({ queryKey: keys.system })
      // The channel's signals go with it -- the delete cascades -- so the
      // signals tab is holding cards for a channel that no longer exists.
      void client.invalidateQueries({ queryKey: keys.signals })
    },
  })
}

/**
 * Add an exchange account, credentials and all.
 *
 * The one request in this client that carries secrets. They go up once, are
 * encrypted at rest under a key the database does not hold, and no endpoint
 * will ever return them -- not even to the owner, not even masked.
 */
export function useDeleteAccount() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (accountId: number) =>
      api<void>(`/api/v1/accounts/${accountId}`, { method: 'DELETE' }),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: keys.accounts })
      void client.invalidateQueries({ queryKey: keys.ready })
      void client.invalidateQueries({ queryKey: keys.system })
    },
  })
}

export function useAddAccount() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (body: AccountCreate) =>
      api<Account>('/api/v1/accounts', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      }),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: keys.accounts })
      // The readiness panel's venue row is derived from this list.
      void client.invalidateQueries({ queryKey: ['health', 'ready'] })
      void client.invalidateQueries({ queryKey: keys.system })
    },
  })
}

export function useReport(range: string) {
  return useQuery({
    queryKey: keys.report(range),
    queryFn: () => api<Report>(`/api/v1/reports?range=${range}`),
    // A report is history. It changes when a trade closes, and the websocket
    // says when that happens -- polling it would be asking a question whose
    // answer already arrives unprompted.
    staleTime: 60_000,
  })
}

// --------------------------------------------------------------- mutations

/**
 * Engage or release the kill switch.
 *
 * The response *is* the new state, so it seeds the cache directly rather than
 * triggering a refetch: the server already answered the question the refetch
 * would ask, and a second round trip would leave the button looking undecided
 * for the length of it.
 */
export function useKillSwitch() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (engaged: boolean) =>
      api<SystemState>('/api/v1/system/kill-switch', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ engaged }),
      }),
    onSuccess: (state) => {
      client.setQueryData(keys.system, state)
    },
  })
}

/**
 * Arm or disarm real money.
 *
 * **The control for this was `useState(false)` until the endpoint existed.** It
 * lit up, it toasted, and the next signal traded or did not exactly as it would
 * have anyway -- the worst kind of broken control, because it reports a safety
 * state it does not hold.
 *
 * The server answers with the whole system state, which is written straight to
 * the cache: arming changes what the dashboard's live badge says and whether a
 * trading channel routes anywhere, and a client that refetched those separately
 * would show the two disagreeing for a moment.
 */
export function useArmLiveTrading() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (armed: boolean) =>
      api<SystemState>('/api/v1/system/live-trading', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ armed }),
      }),
    onSuccess: (state) => {
      client.setQueryData(keys.system, state)
      // A channel that could not route because the arm was off can route now,
      // and the signals list carries the reason it could not.
      void client.invalidateQueries({ queryKey: keys.signals })
    },
  })
}

export function usePause() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (hours: number) =>
      api<SystemState>('/api/v1/system/pause', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ hours }),
      }),
    onSuccess: (state) => {
      client.setQueryData(keys.system, state)
    },
  })
}

/**
 * Ask the server again for everything this session is currently showing.
 *
 * What pull-to-refresh does. On all five screens it used to be
 *
 *     await new Promise((resolve) => setTimeout(resolve, 700))
 *     toast.show({ message: 'refreshed' })
 *
 * -- seven hundred milliseconds of nothing and a claim. It is the gesture an
 * owner reaches for precisely when a screen looks wrong, so of every control in
 * this app it is the one least able to afford being theatre.
 *
 * **Active queries only**, which is every query on a screen that has been
 * opened: the shell keeps tabs mounted once visited, so this refreshes what the
 * owner can actually see plus the tabs they have already been to. `meta` is
 * excluded -- the enum catalogue and the venue list cannot change without a
 * deploy, and a deploy reloads the app.
 *
 * The promise is awaited, so the spinner stays until the data is really back.
 */
export function useRefreshAll() {
  const client = useQueryClient()
  return () =>
    client.refetchQueries({
      type: 'active',
      predicate: (query) => query.queryKey[0] !== 'meta',
    })
}

/**
 * Rotate an exchange account's key, and report what the venue said.
 *
 * The sheet that does this used to be three `setTimeout`s: it animated "verify,
 * encrypt, bump version", toasted success, and made no request at all. The two
 * inputs were not even controlled, so what the owner typed was read by nothing.
 * The endpoint has existed since phase 6 and proves the credential against the
 * venue before storing it -- so the old key kept working and the new one was
 * never stored.
 */
export function useReplaceCredentials() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({
      accountId,
      apiKey,
      apiSecret,
      passphrase,
    }: {
      accountId: number
      apiKey: string
      apiSecret: string
      passphrase?: string
    }) =>
      api<CredentialVerdict>(`/api/v1/accounts/${accountId}/credentials`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          api_key: apiKey,
          api_secret: apiSecret,
          passphrase: passphrase || null,
        }),
      }),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: keys.accounts })
      void client.invalidateQueries({ queryKey: keys.ready })
      void client.invalidateQueries({ queryKey: keys.system })
    },
  })
}

/**
 * Ask the venue whether the *stored* key still works.
 *
 * The button for this waited 1.2 seconds and said yes -- for a revoked key, a
 * blocked IP, a wrong clock, anything. The endpoint writes its answer to the
 * account row, so the health the dashboard shows and the health this reports
 * cannot disagree; that is why the accounts list is invalidated here.
 */
export function useTestAccount() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (accountId: number) =>
      api<CredentialVerdict>(`/api/v1/accounts/${accountId}/test`, { method: 'POST' }),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: keys.accounts })
      void client.invalidateQueries({ queryKey: keys.ready })
    },
  })
}

/**
 * Close a percentage of a position.
 *
 * Invalidated rather than patched, deliberately. What a close actually does is
 * decided by the venue -- the fill price, the remainder, whether it closed the
 * lot because the leftover would have been untradeable -- and guessing any of
 * that on the client would show a number the exchange never agreed to.
 */
export function useClosePosition() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ tradeId, percent }: { tradeId: number; percent: string }) =>
      api<unknown>(`/api/v1/trades/${tradeId}/close`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ percent }),
      }),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: ['trades'] })
      void client.invalidateQueries({ queryKey: keys.system })
    },
  })
}

/**
 * Abandon an entry that has not filled.
 *
 * **The pending card's cancel button used to call `/close`.** Closing needs a
 * position, an unfilled entry has none, and the server answered "the position is
 * already flat" -- so the owner pressed "cancel order", read a refusal, and the
 * order went on resting at the venue. `/cancel` was there all along with its own
 * rules (nothing filled, the venue agrees); nothing in the client called it.
 */
export function useCancelTrade() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (tradeId: number) =>
      api<unknown>(`/api/v1/trades/${tradeId}/cancel`, { method: 'POST' }),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: ['trades'] })
      void client.invalidateQueries({ queryKey: keys.system })
      void client.invalidateQueries({ queryKey: keys.signals })
    },
  })
}

export function useMoveStop() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({
      tradeId,
      price,
      breakEven,
    }: {
      tradeId: number
      price?: string
      breakEven?: boolean
    }) =>
      api<unknown>(`/api/v1/trades/${tradeId}/stop`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ price, break_even: breakEven ?? false }),
      }),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: ['trades'] })
      void client.invalidateQueries({ queryKey: keys.system })
    },
  })
}

// ------------------------------------------------------------ model providers

/**
 * The chain of models that read the messages, in the order they are tried.
 *
 * Settings, not state. It changes when the owner changes it, so it is allowed
 * to sit in the cache rather than be refetched behind every screen.
 */
export function useLlmProviders() {
  return useQuery({
    queryKey: keys.llm,
    queryFn: () => api<LlmProvider[]>('/api/v1/llm-providers'),
    staleTime: 60_000,
  })
}

export function useAddLlmProvider() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (body: LlmProviderCreate) =>
      api<LlmProvider>('/api/v1/llm-providers', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.llm })
      // The readiness panel's `models` row is derived from these, and it is
      // marked critical: with no working model nothing is read at all.
      void client.invalidateQueries({ queryKey: keys.ready })
    },
  })
}

export function useUpdateLlmProvider() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ providerId, patch }: { providerId: number; patch: LlmProviderPatch }) =>
      api<LlmProvider>(`/api/v1/llm-providers/${providerId}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(patch),
      }),

    // Same rule as the channel rows: move the control now, reconcile after. A
    // toggle that waits for a round trip looks broken and gets tapped twice.
    onMutate: async ({ providerId, patch }) => {
      await client.cancelQueries({ queryKey: keys.llm })
      const previous = client.getQueryData<LlmProvider[]>(keys.llm)
      client.setQueryData<LlmProvider[]>(keys.llm, (rows) =>
        rows?.map((row) => (row.provider_id === providerId ? { ...row, ...patch } : row)),
      )
      return { previous }
    },
    onError: (_error, _variables, context) => {
      if (context?.previous) client.setQueryData(keys.llm, context.previous)
    },
    onSettled: () => {
      void client.invalidateQueries({ queryKey: keys.llm })
      void client.invalidateQueries({ queryKey: keys.ready })
    },
  })
}

/** Replace one provider's key. Its own endpoint, so renaming never asks for it. */
export function useSetLlmKey() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: ({ providerId, apiKey }: { providerId: number; apiKey: string }) =>
      api<LlmProvider>(`/api/v1/llm-providers/${providerId}/key`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ api_key: apiKey }),
      }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.llm })
      // The readiness panel's `models` row is derived from these, and it is
      // marked critical: with no working model nothing is read at all.
      void client.invalidateQueries({ queryKey: keys.ready })
    },
  })
}

/**
 * Ask the bot to try a signal again, now.
 *
 * The execution worker re-polls an unacted signal for fifteen minutes and then
 * stops. Every reason a signal reaches no account is one the owner can fix --
 * add a model, enable the account, arm live trading -- and most take longer
 * than fifteen minutes to notice. After that the card said why and there was
 * nothing to do about it but ask the channel to post again.
 *
 * The ordinary path runs, so every gate still applies, including the age gate.
 */
export function useExecuteSignal() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (signalId: number) =>
      api<{ outcomes: { status: string; deny_code: string | null; detail: string }[] }>(
        `/api/v1/signals/${signalId}/execute`,
        { method: 'POST' },
      ),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: keys.signals })
      void client.invalidateQueries({ queryKey: ['trades'] })
      void client.invalidateQueries({ queryKey: keys.system })
    },
  })
}

/**
 * Ask one model to answer, now.
 *
 * Saving a model already checks it -- that is the point, a key that cannot be
 * used must not sit at the top of the chain refusing every signal. This is for
 * afterwards: a key blocked from this address today works from another
 * tomorrow, and Groq refuses about one call in twelve from a sanctioned one, so
 * "it failed once" is not the same as "it is wrong".
 */
export function useCheckLlmProvider() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (providerId: number) =>
      api<LlmCheckResult>(`/api/v1/llm-providers/${providerId}/check`, { method: 'POST' }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.llm })
      // The readiness panel's `models` row is derived from these, and it is
      // marked critical: with no working model nothing is read at all.
      void client.invalidateQueries({ queryKey: keys.ready })
    },
  })
}

/**
 * Set the whole chain's order.
 *
 * The complete list, not one move at a time: the server refuses a partial one,
 * because the rows left out would keep whatever priority they had and the
 * result is an order nobody chose.
 */
export function useReorderLlmProviders() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (providerIds: number[]) =>
      api<LlmProvider[]>('/api/v1/llm-providers/order', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ provider_ids: providerIds }),
      }),

    // Reordering is the one place an optimistic write matters most: the list
    // *is* the control, so a row that does not move until the server answers
    // reads as a drag that did not take.
    onMutate: async (providerIds) => {
      await client.cancelQueries({ queryKey: keys.llm })
      const previous = client.getQueryData<LlmProvider[]>(keys.llm)
      client.setQueryData<LlmProvider[]>(keys.llm, (rows) => {
        if (!rows) return rows
        const byId = new Map(rows.map((row) => [row.provider_id, row]))
        return providerIds.map((id) => byId.get(id)).filter(Boolean) as LlmProvider[]
      })
      return { previous }
    },
    onError: (_error, _variables, context) => {
      if (context?.previous) client.setQueryData(keys.llm, context.previous)
    },
    onSettled: () => {
      void client.invalidateQueries({ queryKey: keys.llm })
      void client.invalidateQueries({ queryKey: keys.ready })
    },
  })
}

export function useDeleteLlmProvider() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (providerId: number) =>
      api<void>(`/api/v1/llm-providers/${providerId}`, { method: 'DELETE' }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.llm })
      // The readiness panel's `models` row is derived from these, and it is
      // marked critical: with no working model nothing is read at all.
      void client.invalidateQueries({ queryKey: keys.ready })
    },
  })
}

// ------------------------------------------------------- account and access

export function useMe() {
  return useQuery({
    queryKey: ['me'],
    queryFn: () => api<Me>('/api/v1/auth/me'),
    staleTime: 60_000,
    retry: false,
  })
}

export function useSubscription() {
  return useQuery({
    queryKey: ['subscription'],
    queryFn: () => api<SubscriptionState>('/api/v1/subscriptions/me'),
    staleTime: 60_000,
    retry: false,
  })
}

export function useTelegramSession() {
  return useQuery({
    queryKey: ['telegram-session'],
    queryFn: () => api<TelegramSession>('/api/v1/telegram/session'),
    staleTime: 10_000,
    retry: false,
  })
}

export function useTelegramChannels(enabled: boolean) {
  return useQuery({
    queryKey: ['telegram-channels'],
    queryFn: () => api<Dialog[]>('/api/v1/telegram/channels'),
    enabled,
    staleTime: 0,
    gcTime: 0,
    retry: false,
  })
}

export function useStartTelegramLogin() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (phone: string) =>
      api<LoginStarted>('/api/v1/telegram/login/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ phone }),
      }),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: ['telegram-session'] })
    },
  })
}

export function useVerifyTelegramLogin() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (body: { login_id: string; code: string; password?: string }) =>
      api<LoginVerified>('/api/v1/telegram/login/verify', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      }),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: ['telegram-session'] })
      void client.invalidateQueries({ queryKey: ['telegram-channels'] })
    },
  })
}

export function useDisconnectTelegram() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: () => api<void>('/api/v1/telegram/session', { method: 'DELETE' }),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: ['telegram-session'] })
    },
  })
}

export function useAddTelegramChannel() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (body: { tg_chat_id?: number; username?: string; mode?: string }) =>
      api<Dialog>('/api/v1/telegram/channels', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      }),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: ['telegram-channels'] })
      void client.invalidateQueries({ queryKey: keys.channels })
    },
  })
}

export function useAdminUsers() {
  return useQuery({
    queryKey: ['admin-users'],
    queryFn: () => api<AdminUser[]>('/api/v1/admin/users'),
    staleTime: 10_000,
    retry: false,
  })
}

export function useAdminPlans() {
  return useQuery({
    queryKey: ['admin-plans'],
    queryFn: () => api<SubscriptionPlan[]>('/api/v1/admin/plans'),
    staleTime: 60_000,
    retry: false,
  })
}

export interface AdminSubscriptionChange {
  owner_id: number
  plan_code: string
  action: 'GRANT' | 'EXTEND' | 'SUSPEND' | 'REACTIVATE' | 'CANCEL'
}

export function useAdminChangeSubscription() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (body: AdminSubscriptionChange) =>
      api<SubscriptionState>('/api/v1/admin/subscriptions', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      }),
    onSuccess: () => {
      // The admin list carries the plan and its end date; the subscription
      // panel carries the acting admin's own entitlements and is untouched.
      void client.invalidateQueries({ queryKey: ['admin-users'] })
    },
  })
}
