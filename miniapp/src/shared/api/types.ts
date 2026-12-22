/**
 * The shapes the server sends.
 *
 * **Every amount is a `string`, and that is not laziness.** Each one is a
 * `Decimal` on the server, and `JSON.parse("0.1")` produces an IEEE double --
 * so a number here would throw away the exactness at the last hop, in the one
 * place nobody would think to look. They are parsed for display and never for
 * arithmetic; anything that needs to *compute* with money asks the server.
 *
 * **Enums are strings, not unions of literals.** The vocabulary is served by
 * `/meta/enums` with both languages, so the client neither spells the values
 * nor knows the words for them. Narrowing these to a union here would put a
 * second copy of the catalogue in TypeScript -- the exact defect that endpoint
 * exists to prevent.
 */

export interface Page<T> {
  items: T[]
  next_cursor: string | null
}

// ------------------------------------------------------------------ system

export interface AccountToday {
  account_id: number
  label: string
  environment: string
  health: string
  open_positions: number
  trades_today: number
  tp_today: number
  sl_today: number
  realized_pnl_today: string
  fees_today: string
}

export interface OpenPosition {
  trade_id: number
  symbol: string
  side: string
  status: string
  qty: string
  avg_entry: string | null
  stop: string | null
  trailed: boolean
  /** The venue has acknowledged the stop. `false` here is the one state this
      whole system exists to prevent, and the screen should say so loudly. */
  protected: boolean
  targets_done: number
  targets_total: number
  /** Whose position. Optional only so an older server still parses. */
  account_id?: number
  /** What a margin percentage is measured against. */
  leverage?: number
  /** The venue's last pushed price, `null` when nothing recent arrived. Never
      fetched to answer the request -- the positions stream carries it and a
      cache holds the newest. A stale one comes back as `null` rather than as an
      old number, because an old number is what somebody would act on. */
  mark: string | null
  /** What the compatibility `mark` field currently contains. */
  price_source?: 'last' | 'mark' | null
  unrealized_pnl: string | null
}

export interface SystemState {
  generated_at: string
  trading_allowed: boolean
  kill_switch: boolean
  kill_reason: string | null
  kill_by: string | null
  paused_until: string | null
  accounts: AccountToday[]
  positions: OpenPosition[]
  channels_trading: number
  channels_monitoring: number
  channels_total: number
  pending_notifications: number
  /** The owner's zone. Render local time from this, never from the device --
      a phone in another country is not the authority on the trading day. */
  timezone: string
  live_trading_enabled: boolean
}

// ------------------------------------------------------------------ trades

export interface TradeSummary {
  trade_id: number
  account_id: number
  account_label: string
  channel_id: number | null
  channel_title: string | null
  symbol: string
  side: string
  status: string
  mode: string
  leverage: number
  /** Which entry rung of its signal this card is; 2+ marks a tiered split. */
  entry_seq: number
  planned_qty: string | null
  filled_qty: string
  closed_qty: string
  avg_entry: string | null
  /** The average fill once there is one, the planned entry until then. */
  entry_price?: string | null
  sl_price: string | null
  initial_sl_price: string | null
  sl_confirmed: boolean
  realized_pnl: string
  fees_paid: string
  /** What it was sized to risk. The closed card divides by it to show R. */
  planned_risk_usd: string | null
  exit_reason: string | null
  targets_done: number
  targets_total: number
  /** The ladder itself. The card draws a price track rather than counting, so
      a summary carrying only "1 of 3" would make that track a second request. */
  targets: { price: string; filled: boolean; share_pct?: string | null }[]
  opened_at: string | null
  closed_at: string | null
  expires_at: string | null
  updated_at: string
}

export interface Leg {
  leg_index: number
  kind: string
  status: string
  target_price: string | null
  share_pct: string | null
  planned_qty: string
  filled_qty: string
  realized_pnl: string | null
  hit_at: string | null
}

/**
 * One order, as the venue knows it.
 *
 * `purpose` and `type` are separate on purpose. `type` is the mechanism and
 * `purpose` is what the order was *for* -- an entry and an emergency close are
 * both `market`, and the timeline has to be able to tell them apart.
 */
export interface Order {
  order_id: number
  client_order_id: string | null
  exchange_order_id: string | null
  purpose: string
  type: string
  status: string
  price: string | null
  amount: string | null
  filled: string
  average: string | null
  reduce_only: boolean
  created_at: string
}

export interface Fill {
  fill_id: number
  price: string
  qty: string
  fee: string
  fee_asset: string | null
  filled_at: string
}

export interface TradeDetail extends TradeSummary {
  bracket_mode: string
  planned_notional_usd: string | null
  funding_paid: string
  deny_reason: string | null
  deny_details: Record<string, unknown> | null
  risk_profile_snapshot: Record<string, unknown> | null
  correlation_id: string | null
  /** The signal it came from, or `null` for a trade nobody's message opened. */
  signal_id: number | null
  legs: Leg[]
  orders: Order[]
  fills: Fill[]
}

// ----------------------------------------------------------------- signals

export interface SignalOutcome {
  account_id: number
  account_label: string
  trade_id: number | null
  status: string
  deny_code: string | null
  /**
   * The numbers behind a refusal, written by whichever gate refused.
   *
   * Its keys vary by rule, so the client renders the ones it recognises and
   * says nothing about the rest -- a screen that guessed at an unknown shape
   * would be inventing an explanation.
   */
  deny_details: Record<string, unknown> | null
  /** A fully localised explanation including the numbers behind the refusal. */
  deny_explanation?: string | null
  /** Final value after the signal, risk-profile and venue ceilings. */
  applied_leverage?: number | null
  filled_qty: string | null
  avg_entry: string | null
}

export interface SignalSummary {
  signal_id: number
  raw_message_id: number
  channel_id: number
  channel_title: string
  signal_type: string
  symbol: string | null
  /** The routed venue's spelling: XAUUSD on MT5, XAU/USDT on crypto. */
  symbol_display?: string | null
  symbol_raw: string | null
  side: string | null
  entry_type?: string | null
  stop_loss: string | null
  leverage_hint: number | null
  targets: { seq: number; kind: string; price: string; price_hi: string | null }[]
  confidence: string
  parser: string
  language: string | null
  reject_reason: string | null
  /**
   * Why this signal reached no account at all.
   *
   * Not the same as `reject_reason`: that one means the parse was refused, this
   * one means the parse was fine and the settings sent it nowhere. A signal
   * with no `outcomes` and no code here has simply not been acted on yet.
   */
  route_denial_code: string | null
  route_denial_detail: string | null
  raw_text: string | null
  posted_at: string | null
  received_at: string
  outcomes: SignalOutcome[]
}

// ---------------------------------------------------------------- accounts

export interface Account {
  account_id: number
  label: string
  exchange: string
  environment: string
  venue_kind?: string
  instrument_kind?: string | null
  is_enabled: boolean
  priority: number
  position_mode: string
  margin_mode: string
  default_leverage: number
  health: string
  health_error: string | null
  last_health_at: string | null
  consecutive_failures: number
  /** A hash, never the key. There is no field here that carries a secret. */
  key_fingerprint: string | null
  key_version: number
  has_credentials: boolean
  /** The venue's last reported balance, as history. `null` until the scheduler
      has taken a sample -- a list endpoint that fetched live balances would fan
      out to the venue once per account. */
  balance_free: string | null
  balance_total: string | null
  /** Named as the venue names it: BingX demo settles in VST, not USDT. */
  balance_asset: string | null
  balance_at: string | null
  /** The last day of total balance, oldest first. Optional for an older server. */
  balance_trend?: string[]
  created_at: string
}

// ---------------------------------------------------------------- settings

export interface Channel {
  channel_id: number
  tg_chat_id: number
  title: string
  username: string | null
  kind: string
  is_private: boolean
  is_enabled: boolean
  language: string
  /** `null` means inherit, which is a real choice and must stay selectable. */
  mode: string | null
  /** What that currently resolves to. The answer the owner is asking for. */
  effective_mode: string
  risk_profile_id: number | null
  monitoring_account_id: number | null
  trading_account_id: number | null
  /** `null` inherits the owner default; the resolved value rides beside it. */
  allow_parallel_same_symbol: boolean | null
  effective_allow_parallel_same_symbol: boolean
  messages_seen: number
  signals_parsed: number
  created_at: string
}

/**
 * What a newly-added channel inherits, and what an override falls back to.
 *
 * The tail of `routing row -> channel -> defaults`. `default_channel_mode` is
 * an account *selector*, not a behaviour flag: monitoring routes to the demo
 * account, trading to the live one, and the executor does the same thing either
 * way.
 */
export interface OwnerDefaults {
  default_channel_mode: string
  monitoring_account_id: number | null
  trading_account_id: number | null
  default_risk_profile_id: number | null
  default_size_multiplier: string
  allow_parallel_same_symbol: boolean
}

export interface Route {
  route_id: number
  channel_id: number
  account_id: number
  account_label: string
  is_enabled: boolean
  risk_profile_id: number | null
  size_multiplier: string
  invert_side: boolean
}

// ----------------------------------------------------------------- reports

export interface EquityPoint {
  at: string
  equity: string
  trade_id: number
}

export interface ReportSlice {
  key: string
  label: string
  trades: number
  wins: number
  win_rate: string
  realized_pnl: string
  fees: string
}

export interface Report {
  since: string
  until: string
  trades: number
  wins: number
  losses: number
  win_rate: string
  realized_pnl: string
  fees: string
  net: string
  /** `null` when nothing recorded a planned risk. Not zero -- "no data" and
      "broke even" are different and a zero reads as the second. */
  avg_r: string | null
  best: string
  worst: string
  max_drawdown: string
  equity: EquityPoint[]
  /** Every trade in the window. An average is a summary of a shape, and the
      screen draws the shape. `r` is null where nothing recorded a planned
      risk -- not zero, which would sit in the middle of the histogram as if
      the trade had broken even. */
  closed: {
    trade_id: number
    channel: string
    symbol: string
    r: string | null
    net: string
    exit: string | null
  }[]
  by_channel: ReportSlice[]
  by_symbol: ReportSlice[]
  by_account: ReportSlice[]
  /** Resolved outcomes only: signals = wins + losses + rejected. */
  signals: {
    signals: number
    wins: number
    losses: number
    rejected: number
    open: number
  }
  daily: { day: string; net: string; trades: number; wins: number }[]
  balance: { at: string; total: string }[]
}

// ----------------------------------------------------------- risk profiles

/**
 * The rules a signal is sized and refused by.
 *
 * Flat, and every field is one the owner is entitled to set -- anything the
 * server leaves out of this is a rule they can be bound by and cannot read,
 * which is how `side_filter`, `on_unprotected`, `on_edit` and both signal-age
 * limits went missing until a test derived itself from the model.
 */
export interface RiskProfile {
  profile_id: number
  name: string
  is_default: boolean

  risk_mode: string
  risk_value: string
  max_risk_pct: string
  on_insufficient_margin: string
  max_margin_utilization_pct: string

  leverage_mode: string
  leverage: number
  max_leverage: number
  margin_mode: string

  tp_count: number
  tp_shares: string[]
  use_signal_sl: boolean
  use_signal_tp: boolean
  /** Open a signal stop-only when every target is already behind the price. */
  enter_without_target: boolean
  default_sl_pct: string
  default_tp_pct: string
  default_sl_pips: string
  default_tp_pips: string
  default_tp_pcts: string[]
  max_sl_distance_pct: string

  entry_mode: string
  max_entries: number
  entry_allocation: string[]
  order_type: string
  slippage_bps: number

  trailing_enabled: boolean
  trailing_rules: Record<string, unknown>[]

  daily_sl_limit: number
  daily_loss_usd_limit: string | null
  daily_profit_target_usd: string | null
  max_open_positions: number
  max_open_positions_per_symbol: number
  max_total_notional_usd: string | null
  max_position_notional_usd: string | null
  min_notional_usd: string | null
  cooldown_seconds_per_symbol: number

  on_unprotected: string
  side_filter: string
  on_edit: string
  signal_expiration_minutes: number
  max_signal_age_seconds: number

  trade_window_from: number
  trade_window_to: number
  trade_days: number[]
  timezone: string
  allow_symbols: string[]
  block_symbols: string[]
}

/** A partial edit. Only what is sent is applied, so this is all optional. */
export type RiskProfilePatch = Partial<
  Pick<
    RiskProfile,
    | 'risk_mode'
    | 'risk_value'
    | 'max_risk_pct'
    | 'max_margin_utilization_pct'
    | 'max_leverage'
    | 'leverage'
    | 'leverage_mode'
    | 'entry_mode'
    | 'max_entries'
    | 'on_insufficient_margin'
    | 'on_unprotected'
    | 'side_filter'
    | 'enter_without_target'
    | 'default_sl_pct'
    | 'default_tp_pct'
    | 'default_sl_pips'
    | 'default_tp_pips'
    | 'daily_sl_limit'
    | 'daily_loss_usd_limit'
    | 'max_open_positions'
    | 'max_open_positions_per_symbol'
    | 'max_total_notional_usd'
    // The ladder the shares sheet edits. `tp_count` is deliberately absent:
    // the server derives it from this array's length, because the two are tied
    // by a CHECK and a client able to send both is a client able to send them
    // disagreeing.
    | 'tp_shares'
    | 'signal_expiration_minutes'
    | 'trailing_enabled'
    | 'trailing_rules'
  >
>

/**
 * A starter posture for the gates -- a button that fills the form, not a mode.
 *
 * **These were two rows in the database and it was the wrong shape.** The seed
 * wrote «محافظه‌کارانه» and «تهاجمی» as two profiles while this app edits exactly
 * one of them, so the aggressive row was an orphan nobody could see or choose,
 * and the *name* stopped describing the rules the moment a gate was edited.
 *
 * `gates` is an untyped bag on purpose: it is applied to whatever rows the sheet
 * already draws and posted back through the ordinary `PATCH`, so what a template
 * sets is a server decision alone. Every value arrives in the spelling that
 * endpoint expects -- decimals as strings, enums as their wire value.
 */
export interface RiskTemplate {
  code: string
  fa: string
  en: string
  fa_note: string
  en_note: string
  /** Which account family the numbers are for; the sheet shows one set. */
  venue: 'crypto_perp' | 'mt5'
  gates: Record<string, string | number | boolean>
}

/**
 * Which notifications the owner gets.
 *
 * `silenceable` is the server's answer to "what can I turn off", so the screen
 * renders a switch only where there is one. A toggle for an unprotected
 * position that the server ignores is worse than no toggle at all: it reads as
 * off while the alert keeps arriving, or the owner believes they silenced
 * something and stops looking for it.
 */
export interface NotificationPrefs {
  /** Currently off. Muted rather than wanted, so a new kind arrives by default. */
  muted: string[]
  silenceable: string[]
}

// --------------------------------------------------------------- onboarding

/**
 * A chat the owner's Telegram account can read.
 *
 * `tg_chat_id` is the *bare* id. Telegram spells one channel two ways and the
 * server folds both to this one before comparing, which is why `already_added`
 * can be trusted: see `src/ingestion/identity.py`.
 */
export interface Dialog {
  tg_chat_id: number
  title: string
  username: string | null
  kind: string
  is_private: boolean
  /** Already watched. Shown rather than hidden, so this matches Telegram. */
  already_added: boolean
  enabled?: boolean
}

/** One venue, and what it needs before it can hold a credential. */
export interface Venue {
  code: string
  fa: string
  en: string
  /** Which secrets this venue wants. BingX takes two; some want three.
   *
   * `required` and `secret` travel with each field because the server declares
   * them -- `required` so a future optional field needs no client change, and
   * `secret` so the form knows which inputs to mask without a list of its own.
   */
  credential_fields: { name: string; required: boolean; secret: boolean }[]
  environments: string[]
  shared_credential: boolean
}

export interface VenueList {
  venues: Venue[]
}

/** A new exchange account, on its way in. Never on its way out. */
export interface AccountCreate {
  label: string
  exchange: string
  environment: string
  venue_kind?: string
  api_key?: string
  api_secret?: string
  passphrase?: string
  login?: number
  password?: string
  server?: string
  default_leverage?: number
}

/**
 * One model the parser may call, and where it sits in the chain.
 *
 * Which provider answers is a question that changes with the weather -- Groq
 * refuses roughly one call in twelve from a sanctioned address at the network
 * edge, and Google geo-checks the API key rather than the connection -- so the
 * order is a setting the owner holds, not configuration on the box.
 *
 * **There is no field here that carries a key.** `key_fingerprint` is a
 * truncated hash, which is enough to say *which* key is configured; the key
 * itself only ever travels inward.
 */
/** What the venue said when a key was tried, on rotation or on demand. */
export interface CredentialVerdict {
  ok: boolean
  /** The venue's own sentence. "Incorrect apiKey" and "IP not allowed" send the
   *  owner to completely different places, so it is shown verbatim. */
  detail: string
  /** Present on success, so the owner can see the key reached the account they
   *  meant rather than a different one. */
  balance_usd: string | null
}

export interface LlmProvider {
  provider_id: number
  label: string
  provider: 'groq' | 'openrouter' | 'gemini' | 'openai_compat' | 'ollama'
  model: string
  base_url: string | null
  /** Lower is tried first. The server sorts; this is sent so the client can say so. */
  priority: number
  is_enabled: boolean
  key_fingerprint: string | null
  /**
   * What happened the last time this model was actually asked to answer.
   *
   * `null` is a third state and not a failure: never checked. Every row that
   * existed before the check did is in it, and drawing that as a red cross
   * would accuse a working model of being broken.
   */
  last_check_ok: boolean | null
  last_checked_at: string | null
  /** The provider's own sentence when it refused. Rendered, never translated. */
  last_check_error: string | null
  created_at: string
}

/** One real call to a model, and what it said. */
export interface LlmCheckResult {
  ok: boolean
  detail: string
  /** True when waiting is the answer: a timeout or a rate limit, not a bad key. */
  retryable: boolean
  provider: LlmProvider
}

export interface LlmProviderCreate {
  label: string
  provider: LlmProvider['provider']
  model: string
  base_url?: string | null
  /** Write-only, like an exchange secret. Never comes back. */
  api_key?: string | null
}

export type LlmProviderPatch = Partial<
  Pick<LlmProvider, 'label' | 'model' | 'base_url' | 'is_enabled'>
>

// ------------------------------------------------------- account and access

export interface OwnerProfile {
  id: number
  telegram_user_id: number
  first_name: string | null
  username: string | null
  language: string
  timezone: string
  photo_url?: string | null
  role: string
  status: string
}

export interface Entitlements {
  status: string | null
  period_end: string | null
  max_accounts: number
  max_channels: number
  can_trade: boolean
  can_read: boolean
  days_remaining: number
}

export interface Me {
  owner: OwnerProfile
  entitlements: Entitlements
}

export interface SubscriptionPlan {
  id: number
  code: string
  name_fa: string
  name_en: string
  duration_days: number
  price_usd: string
  max_accounts: number
  max_channels: number
  is_trial: boolean
  is_active: boolean
}

export interface SubscriptionState {
  status: string | null
  plan: SubscriptionPlan | null
  period_start: string | null
  period_end: string | null
  entitlements: Entitlements
}

export interface TelegramSession {
  status: string
  phone_masked: string | null
  connected_at: string | null
  last_seen_at: string | null
  last_error: string | null
  is_enabled: boolean
}

export interface LoginStarted {
  login_id: string
  expires_at: string
}

export interface LoginVerified {
  status: string
  phone_masked: string | null
  connected_at: string | null
}

export interface AdminUser {
  owner: OwnerProfile
  subscription_status: string | null
  subscription_end: string | null
  plan_code: string | null
  session_status: string | null
}
