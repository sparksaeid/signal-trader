/**
 * A query client with the answers already in it.
 *
 * The screen tests are about layout, language and what a control offers -- not
 * about the network. Letting them make real requests would make every one of
 * them a test of `fetch` as well, failing for reasons that have nothing to do
 * with what they assert.
 *
 * So the cache is seeded directly and retries are off. A screen mounted this
 * way is already past its loading state on the first render, which is what
 * those assertions were written against.
 *
 * The fixtures here are deliberately the *server's* shapes rather than the
 * screen's. They go through the same adapters production does, so a change to
 * an adapter that breaks a card breaks these too -- which is the whole reason
 * to seed at this layer rather than to stub the adapter.
 *
 * **Names in the fixtures are Latin on purpose.** `english.test.tsx` scans a
 * rendered screen for Persian characters and fails on any it finds. A Persian
 * *channel title* in the English UI is correct -- nobody translates the name of
 * a channel -- but that test cannot tell copy from data, and a fixture that
 * made it fail would cost the check its meaning rather than find a bug.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render } from '@testing-library/react'
import type { ReactNode } from 'react'

import { ToastProvider } from '@/components/ui/Toast'
import type { ReadyResponse } from '@/shared/api/client'
import { type EnumCatalogue, enumKeys } from '@/shared/api/enums'
import { keys } from '@/shared/api/queries'
import type {
  Account,
  AdminUser,
  Channel,
  Dialog,
  Me,
  Page,
  Report,
  SignalSummary,
  NotificationPrefs,
  OwnerDefaults,
  RiskProfile,
  SubscriptionPlan,
  VenueList,
  Route,
  SystemState,
  TradeSummary,
} from '@/shared/api/types'

export function tradeFixture(overrides: Partial<TradeSummary> = {}): TradeSummary {
  return {
    trade_id: 1,
    account_id: 1,
    account_label: 'bingx-testnet',
    channel_id: 2,
    channel_title: 'Test Signals',
    symbol: 'BTC/USDT:USDT',
    side: 'long',
    status: 'open',
    mode: 'live',
    leverage: 5,
    entry_seq: 1,
    planned_qty: '0.1',
    planned_risk_usd: '20',
    filled_qty: '0.1',
    closed_qty: '0',
    avg_entry: '70000',
    sl_price: '68000',
    initial_sl_price: '68000',
    sl_confirmed: true,
    realized_pnl: '0',
    fees_paid: '1.2',
    exit_reason: null,
    targets_done: 1,
    targets_total: 3,
    targets: [
      { price: '72000', filled: true },
      { price: '73000', filled: false },
      { price: '74000', filled: false },
    ],
    opened_at: new Date(Date.now() - 90 * 60_000).toISOString(),
    closed_at: null,
    expires_at: null,
    updated_at: new Date().toISOString(),
    ...overrides,
  }
}

/** Enough rows that a bucket filter and an account filter both have work to do. */
export const TRADES: Page<TradeSummary> = {
  items: [
    tradeFixture(),
    tradeFixture({
      trade_id: 2,
      symbol: 'ETH/USDT:USDT',
      side: 'short',
      account_label: 'paper',
      sl_confirmed: false,
      avg_entry: '3000',
      sl_price: '3100',
      initial_sl_price: '3100',
      targets: [{ price: '2800', filled: false }],
      targets_done: 0,
      targets_total: 1,
    }),
    tradeFixture({
      trade_id: 3,
      symbol: 'SOL/USDT:USDT',
      status: 'pending',
      filled_qty: '0',
      avg_entry: null,
      opened_at: null,
    }),
    // A second account in the pending bucket, so the account filter has
    // something to narrow -- the chips must survive narrowing to one row.
    tradeFixture({
      trade_id: 5,
      symbol: 'XRP/USDT:USDT',
      status: 'pending',
      account_label: 'paper',
      filled_qty: '0',
      avg_entry: null,
      opened_at: null,
    }),
    tradeFixture({
      trade_id: 4,
      symbol: 'DOGE/USDT:USDT',
      status: 'closed',
      realized_pnl: '212.4',
      exit_reason: 'take_profit',
      closed_at: new Date().toISOString(),
      // The second rung of a tiered signal, so the badge has a row to live on.
      entry_seq: 2,
    }),
  ],
  next_cursor: null,
}

export const SYSTEM: SystemState = {
  generated_at: new Date().toISOString(),
  trading_allowed: true,
  kill_switch: false,
  kill_reason: null,
  kill_by: null,
  paused_until: null,
  accounts: [
    {
      account_id: 1,
      label: 'bingx-testnet',
      environment: 'testnet',
      health: 'healthy',
      open_positions: 2,
      trades_today: 4,
      tp_today: 3,
      sl_today: 1,
      realized_pnl_today: '128.4',
      fees_today: '4.2',
    },
  ],
  positions: [
    {
      trade_id: 1,
      symbol: 'BTC/USDT:USDT',
      side: 'long',
      status: 'open',
      qty: '0.1',
      avg_entry: '70000',
      stop: '68000',
      trailed: false,
      protected: true,
      targets_done: 1,
      targets_total: 3,
      mark: '71000',
      unrealized_pnl: '41.2',
    },
    {
      trade_id: 2,
      symbol: 'ETH/USDT:USDT',
      side: 'short',
      status: 'open',
      qty: '1',
      avg_entry: '3000',
      stop: '3100',
      trailed: false,
      // An unprotected position: the dashboard leads with these, and a fixture
      // without one would leave that panel untested.
      protected: false,
      targets_done: 0,
      targets_total: 2,
      mark: null,
      unrealized_pnl: null,
    },
  ],
  channels_trading: 1,
  channels_monitoring: 2,
  channels_total: 3,
  pending_notifications: 0,
  timezone: 'Asia/Tehran',
  live_trading_enabled: false,
}

export function signalFixture(overrides: Partial<SignalSummary> = {}): SignalSummary {
  return {
    signal_id: 1,
    raw_message_id: 10,
    channel_id: 2,
    channel_title: 'Test Signals',
    signal_type: 'open',
    symbol: 'BTC/USDT:USDT',
    symbol_raw: 'BTC',
    side: 'long',
    stop_loss: '68000',
    leverage_hint: 5,
    // Entries and take-profits arrive in ONE list, told apart by `kind` --
    // which is what the server sends and what this fixture used to omit. With
    // no entry row, an adapter that never filled `entries` looked correct.
    targets: [
      { seq: 1, kind: 'entry', price: '70000', price_hi: null },
      { seq: 1, kind: 'tp', price: '72000', price_hi: null },
      { seq: 2, kind: 'tp', price: '74000', price_hi: null },
    ],
    confidence: '0.92',
    parser: 'llm',
    language: 'fa',
    reject_reason: null,
    route_denial_code: null,
    route_denial_detail: null,
    raw_text: 'BTC LONG entry 70000 sl 68000 tp 72000 74000',
    posted_at: new Date(Date.now() - 12 * 60_000).toISOString(),
    received_at: new Date(Date.now() - 12 * 60_000).toISOString(),
    outcomes: [
      {
        account_id: 1,
        account_label: 'bingx-testnet',
        trade_id: 1,
        status: 'open',
        deny_code: null,
        deny_details: null,
        applied_leverage: 5,
        filled_qty: null,
        avg_entry: null,
      },
    ],
    ...overrides,
  }
}

/** One traded, one refused: the card shows both and the tabs count both. */
export const SIGNALS: Page<SignalSummary> = {
  items: [
    signalFixture(),
    signalFixture({
      signal_id: 2,
      symbol: 'ETH/USDT:USDT',
      symbol_raw: 'ETH',
      side: 'short',
      channel_id: 3,
      channel_title: 'Alpha Calls',
      outcomes: [
        {
          account_id: 1,
          account_label: 'bingx-testnet',
          trade_id: 2,
          status: 'denied',
          deny_code: 'max_total_notional',
          deny_details: null,
          filled_qty: null,
          avg_entry: null,
        },
      ],
    }),
    signalFixture({
      signal_id: 3,
      symbol: 'SOL/USDT:USDT',
      symbol_raw: 'SOL',
      channel_id: 3,
      channel_title: 'Alpha Calls',
      outcomes: [
        {
          account_id: 1,
          account_label: 'bingx-testnet',
          trade_id: 3,
          status: 'denied',
          deny_code: 'max_total_notional',
          deny_details: null,
          filled_qty: null,
          avg_entry: null,
        },
      ],
    }),
  ],
  next_cursor: null,
}

/**
 * `/meta/venues`, as the account form reads it.
 *
 * A snapshot of what the server builds, the same way the enum fixture below is
 * -- the venue list is what decides which credential fields the form renders
 * and which environments it offers, so a fixture that invented them would be
 * testing a form nobody ships.
 */
export const VENUES: VenueList = {
  venues: [
    {
      code: 'bingx',
      fa: 'BingX',
      en: 'BingX',
      credential_fields: [
        { name: 'api_key', required: true, secret: true },
        { name: 'api_secret', required: true, secret: true },
      ],
      environments: ['live', 'testnet'],
      shared_credential: true,
    },
    {
      code: 'paper',
      fa: 'شبیه‌ساز کاغذی',
      en: 'Paper simulator',
      credential_fields: [],
      environments: ['paper'],
      shared_credential: true,
    },
  ],
}

/** The deny vocabulary, as `/meta/enums` serves it.
 *
 * Copied verbatim from `src/domain/deny.py` -- which is the point of the
 * endpoint: there is one catalogue, in Python, and this fixture is a snapshot
 * of it rather than a second edition. A wording change on the server should
 * make a test that asserts the old prose fail.
 */
export const ENUMS: EnumCatalogue = {
  generated_at: new Date().toISOString(),
  enums: {
    deny_code: [
      {
        value: 'max_total_notional',
        fa: 'سقف ارزش کل پوزیشن‌ها پر است',
        en: 'The total notional cap is reached',
      },
      {
        value: 'daily_loss_limit',
        fa: 'سقف زیان روزانه پر شده است',
        en: 'The daily loss limit is reached',
      },
      {
        value: 'kill_switch',
        fa: 'کلید توقف اضطراری فعال است',
        en: 'The kill switch is engaged',
      },
    ],
    // The gates sheet's choices. Snapshots of `notifications/labels.py`, the
    // same way the deny codes above are -- the client holds no copy of the risk
    // vocabulary, so a fixture is the only place these words appear in TS.
    // The routing control renders these, and `labelFor` falls back to the raw
    // value when the catalogue has no entry -- so a fixture missing them shows
    // "monitoring" in a Persian UI and no test would say why.
    // Why a signal reached no account at all. Without these the card renders
    // the raw code -- `no_account_for_mode` -- to a Persian-speaking owner.
    route_denial: [
      {
        value: 'live_not_armed',
        fa: 'معامله‌ی واقعی مسلح نیست.',
        en: 'Live trading is not armed.',
      },
      {
        value: 'no_account_for_mode',
        fa: 'برای حالت این کانال حسابی انتخاب نشده.',
        en: "No account is chosen for this channel's mode.",
      },
    ],
    // Why a message never became a signal at all -- the third refusal
    // vocabulary, and the one nothing rendered until the card started reading
    // `reject_reason`. `group` is part of the contract, not decoration: `bot`
    // is what tells the owner their message is not the thing to fix.
    reject_code: [
      {
        value: 'llm_unavailable',
        fa: 'هیچ‌کدام از مدل‌ها در دسترس نبودند؛ پیام خوانده نشد',
        en: 'No model was reachable, so the message was never read',
        group: 'bot',
      },
      {
        value: 'no_model',
        fa: 'هیچ مدلی تنظیم نشده. از صفحه‌ی «مدل‌ها» یک مدل اضافه کنید',
        en: 'No model is configured. Add one on the Models screen',
        group: 'bot',
      },
      {
        value: 'stop_wrong_side',
        fa: 'حد ضرر در سمت اشتباه ورود است',
        en: 'The stop sits on the wrong side of the entry',
        group: 'message',
      },
    ],
    channel_mode: [
      { value: 'monitoring', fa: 'پایش', en: 'Monitoring' },
      { value: 'trading', fa: 'معامله', en: 'Trading' },
    ],
    risk_mode: [
      { value: 'percent_balance', fa: 'درصدی از موجودی', en: 'Percent of balance' },
      { value: 'fixed_usd', fa: 'مبلغ ثابت', en: 'Fixed amount' },
      { value: 'fixed_qty', fa: 'حجم ثابت', en: 'Fixed quantity' },
      { value: 'fixed_margin', fa: 'مارجین ثابت', en: 'Fixed margin' },
    ],
    entry_mode: [
      { value: 'first_only', fa: 'فقط قیمت اول', en: 'First price only' },
      { value: 'average', fa: 'میانگین بازه', en: 'Average of the range' },
      { value: 'ladder', fa: 'پلکانی در بازه', en: 'Laddered across the range' },
    ],
    on_insufficient_margin: [
      { value: 'shrink', fa: 'کوچک کردن حجم', en: 'Shrink the size' },
      { value: 'deny', fa: 'رد کردن معامله', en: 'Refuse the trade' },
    ],
    on_unprotected: [
      { value: 'close', fa: 'بستن پوزیشن', en: 'Close it' },
      { value: 'alert_only', fa: 'نگه داشتن و هشدار', en: 'Keep it and alert' },
    ],
    // Titles and glyphs for the notification sheet. The icon is part of the
    // server's vocabulary too: it is what the owner reads in a notification
    // shade before deciding to open it, so the two must not drift.
    notification_kind: [
      { value: 'tp_hit', fa: 'هدف خورد', en: 'Target hit', icon: '🎯' },
      { value: 'sl_hit', fa: 'حد ضرر خورد', en: 'Stop-loss hit', icon: '🛑' },
      { value: 'position_opened', fa: 'پوزیشن باز شد', en: 'Position opened', icon: '🟢' },
      { value: 'signal_denied', fa: 'سیگنال رد شد', en: 'Signal denied', icon: '🚫' },
      {
        value: 'protection_failed',
        fa: 'پوزیشن بدون حفاظت',
        en: 'Position unprotected',
        icon: '🚨',
      },
      { value: 'kill_switch', fa: 'کلید توقف', en: 'Kill switch', icon: '⛔' },
    ],
    side_filter: [
      { value: 'both', fa: 'هر دو', en: 'Both' },
      { value: 'long_only', fa: 'فقط لانگ', en: 'Long only' },
      { value: 'short_only', fa: 'فقط شورت', en: 'Short only' },
    ],
  },
}

/**
 * `/health/ready`, with everything configured.
 *
 * The settings panel derives every row from this, so a fixture that lied here
 * would put the old hard-coded ticks back by another route.
 */
export const READY: ReadyResponse = {
  status: 'ready',
  checks: {
    config: { ok: true, missing_env: [] },
    proxy: { enabled: false, telegram: false, exchanges: false, llm: false },
    trading: { live_enabled: false },
    database: { ok: true },
    exchanges: { ok: true, accounts: 2, unhealthy: 0 },
  },
}

/** Notification preferences, with nothing muted. */
export const NOTIFICATION_PREFS: NotificationPrefs = {
  muted: [],
  // As `enums.SILENCEABLE` has it: no `signal_received` (nothing sends it), and
  // `entry_withdrawn` for an entry that ended without filling.
  silenceable: [
    'signal_denied',
    'orders_registered',
    'position_opened',
    'tp_hit',
    'sl_hit',
    'trailing_moved',
    'position_closed',
    'entry_withdrawn',
    'order_failed',
    'daily_summary',
  ],
}

/**
 * The starter postures, as `/meta/risk-templates` serves them.
 *
 * Kept in the shape the server actually sends -- decimals as strings, enums as
 * their wire value -- because the gates sheet parses them, and a fixture that
 * hands it numbers would test a client that does not exist.
 */
export const RISK_TEMPLATES = {
  templates: [
    {
      code: 'conservative',
      fa: 'محافظه‌کارانه',
      en: 'Conservative',
      fa_note: 'ریسک کم، اهرم پایین.',
      en_note: 'Small risk, low leverage.',
      venue: 'crypto_perp',
      gates: {
        risk_mode: 'percent_balance',
        risk_value: '0.5',
        max_leverage: 10,
        max_open_positions: 3,
        daily_sl_limit: 2,
        entry_mode: 'first_only',
        max_entries: 1,
        on_insufficient_margin: 'shrink',
        on_unprotected: 'close',
        side_filter: 'both',
      },
    },
    {
      code: 'aggressive',
      fa: 'تهاجمی',
      en: 'Aggressive',
      fa_note: 'ریسک بیشتر، اهرم بالاتر.',
      en_note: 'More risk, higher leverage.',
      venue: 'crypto_perp',
      gates: {
        risk_mode: 'percent_balance',
        risk_value: '2',
        max_leverage: 25,
        max_open_positions: 8,
        daily_sl_limit: 4,
        entry_mode: 'ladder',
        max_entries: 3,
        on_insufficient_margin: 'shrink',
        on_unprotected: 'close',
        side_filter: 'both',
      },
    },
    {
      code: 'forex_conservative',
      fa: 'فارکس محافظه‌کارانه',
      en: 'Forex conservative',
      fa_note: 'ریسک کم، اهرم بروکر.',
      en_note: 'Small risk, broker leverage.',
      venue: 'mt5',
      gates: {
        risk_mode: 'percent_balance',
        risk_value: '0.5',
        max_leverage: 100,
        max_open_positions: 3,
        daily_sl_limit: 2,
        entry_mode: 'first_only',
        max_entries: 1,
        on_insufficient_margin: 'shrink',
        on_unprotected: 'close',
        side_filter: 'both',
      },
    },
    {
      code: 'forex_active',
      fa: 'فارکس فعال',
      en: 'Forex active',
      fa_note: 'ریسک بیشتر، اهرم بالاتر.',
      en_note: 'More risk, higher leverage.',
      venue: 'mt5',
      gates: {
        risk_mode: 'percent_balance',
        risk_value: '1.5',
        max_leverage: 200,
        max_open_positions: 5,
        daily_sl_limit: 4,
        entry_mode: 'first_only',
        max_entries: 1,
        on_insufficient_margin: 'shrink',
        on_unprotected: 'close',
        side_filter: 'both',
      },
    },
  ],
}

/** The default risk profile, as `/risk-profiles` serves it. */
export const PROFILES: RiskProfile[] = [
  {
    profile_id: 1,
    name: 'پیش‌فرض',
    is_default: true,
    risk_mode: 'percent_balance',
    risk_value: '1',
    max_risk_pct: '2',
    on_insufficient_margin: 'shrink',
    max_margin_utilization_pct: '50',
    leverage_mode: 'fixed',
    leverage: 5,
    max_leverage: 20,
    margin_mode: 'isolated',
    tp_count: 3,
    // Deliberately not the Mini App's `DEFAULT_SHARES` placeholder: when the
    // two agree, a sheet that never reads the server still shows the right
    // numbers and the test proving it reads the server cannot fail.
    tp_shares: ['50', '30', '20'],
    use_signal_sl: true,
    use_signal_tp: true,
    enter_without_target: false,
    default_sl_pct: '2',
    default_tp_pct: '3',
    default_sl_pips: '20',
    default_tp_pips: '40',
    default_tp_pcts: ['1', '2', '3'],
    max_sl_distance_pct: '10',
    entry_mode: 'first_only',
    max_entries: 1,
    entry_allocation: ['100'],
    order_type: 'market',
    slippage_bps: 10,
    trailing_enabled: false,
    trailing_rules: [],
    daily_sl_limit: 3,
    daily_loss_usd_limit: null,
    daily_profit_target_usd: null,
    max_open_positions: 5,
    max_open_positions_per_symbol: 1,
    max_total_notional_usd: '1000',
    max_position_notional_usd: null,
    min_notional_usd: null,
    cooldown_seconds_per_symbol: 60,
    on_unprotected: 'close',
    side_filter: 'both',
    on_edit: 'amend',
    signal_expiration_minutes: 60,
    max_signal_age_seconds: 300,
    trade_window_from: 0,
    trade_window_to: 24,
    trade_days: [0, 1, 2, 3, 4, 5, 6],
    timezone: 'Asia/Tehran',
    allow_symbols: [],
    block_symbols: [],
  },
]

/**
 * A window with enough shape to draw.
 *
 * Twelve closed trades rather than two: a distribution needs enough rows to
 * have a form, and the reports screen's assertions are about what that form
 * shows -- expectancy, a profit factor, a ranking of channels.
 */
export const REPORT: Report = (() => {
  const rows = Array.from({ length: 12 }, (_, i) => {
    const won = i % 3 !== 0
    const r = won ? 1.4 + (i % 4) * 0.3 : -1
    return {
      trade_id: i + 1,
      channel: i % 2 === 0 ? 'Test Signals' : 'Alpha Calls',
      symbol: ['BTC/USDT:USDT', 'ETH/USDT:USDT', 'SOL/USDT:USDT'][i % 3],
      r: r.toFixed(2),
      net: (r * 21).toFixed(2),
      exit: won ? 'tp' : 'sl',
    }
  })
  const net = rows.reduce((sum, row) => sum + Number(row.net), 0)
  const wins = rows.filter((row) => Number(row.net) > 0).length
  let running = 0
  return {
    since: new Date(Date.now() - 30 * 86_400_000).toISOString(),
    until: new Date().toISOString(),
    trades: rows.length,
    wins,
    losses: rows.length - wins,
    win_rate: ((wins / rows.length) * 100).toFixed(2),
    realized_pnl: net.toFixed(2),
    fees: '51.2',
    net: (net - 51.2).toFixed(2),
    avg_r: (rows.reduce((sum, r) => sum + Number(r.r), 0) / rows.length).toFixed(2),
    best: '75.6',
    worst: '-21',
    max_drawdown: '42',
    equity: rows.map((row, i) => {
      running += Number(row.net)
      return {
        at: new Date(Date.now() - (rows.length - i) * 3_600_000).toISOString(),
        equity: running.toFixed(2),
        trade_id: row.trade_id,
      }
    }),
    closed: rows,
    by_channel: [
      {
        key: '2',
        label: 'Test Signals',
        trades: 6,
        wins: 4,
        win_rate: '66.67',
        realized_pnl: '120',
        fees: '25',
      },
      {
        key: '3',
        label: 'Alpha Calls',
        trades: 6,
        wins: 4,
        win_rate: '66.67',
        realized_pnl: '80',
        fees: '26.2',
      },
    ],
    by_symbol: [],
    by_account: [],
    signals: { signals: 12, wins, losses: rows.length - wins, rejected: 0, open: 2 },
    daily: Array.from({ length: 7 }, (_, index) => ({
      day: new Date(Date.now() - (6 - index) * 86_400_000).toISOString().slice(0, 10),
      net: index % 2 === 0 ? '18' : '-7',
      trades: 1,
      wins: index % 2 === 0 ? 1 : 0,
    })),
    balance: Array.from({ length: 7 }, (_, index) => ({
      at: new Date(Date.now() - (6 - index) * 86_400_000).toISOString(),
      total: String(99_000 + index * 25),
    })),
  }
})()

export const ACCOUNTS: Account[] = [
  {
    account_id: 1,
    label: 'bingx-testnet',
    exchange: 'bingx',
    environment: 'testnet',
    is_enabled: true,
    priority: 1,
    position_mode: 'hedge',
    margin_mode: 'isolated',
    default_leverage: 5,
    health: 'healthy',
    health_error: null,
    last_health_at: new Date().toISOString(),
    consecutive_failures: 0,
    key_fingerprint: '43044e18',
    key_version: 1,
    has_credentials: true,
    balance_free: '10480.5',
    balance_total: '10480.5',
    balance_asset: 'VST',
    balance_at: new Date().toISOString(),
    created_at: new Date().toISOString(),
  },
]

export const DIALOGS: Dialog[] = [
  {
    tg_chat_id: -1007001,
    title: 'Alpha Calls',
    username: 'alpha_calls',
    kind: 'channel',
    is_private: false,
    already_added: false,
  },
  {
    tg_chat_id: -1007002,
    title: 'Gold Desk',
    username: null,
    kind: 'channel',
    is_private: true,
    already_added: true,
  },
  {
    tg_chat_id: -1007003,
    title: 'Crypto Night',
    username: 'crypto_night',
    kind: 'group',
    is_private: false,
    already_added: false,
  },
]

export const CHANNELS: Channel[] = [
  {
    channel_id: 2,
    tg_chat_id: -100777,
    title: 'Test Signals',
    username: null,
    kind: 'channel',
    is_private: true,
    is_enabled: true,
    language: 'fa',
    // Inherits, which is a real choice and must render as one.
    mode: null,
    effective_mode: 'monitoring',
    risk_profile_id: null,
    allow_parallel_same_symbol: null,
    effective_allow_parallel_same_symbol: false,
    monitoring_account_id: 1,
    trading_account_id: null,
    messages_seen: 42,
    signals_parsed: 18,
    created_at: new Date().toISOString(),
  },
  {
    channel_id: 3,
    tg_chat_id: -100888,
    title: 'Alpha Calls',
    username: 'alphacalls',
    kind: 'channel',
    is_private: false,
    is_enabled: true,
    language: 'fa',
    mode: 'trading',
    effective_mode: 'trading',
    risk_profile_id: null,
    allow_parallel_same_symbol: null,
    effective_allow_parallel_same_symbol: false,
    monitoring_account_id: null,
    trading_account_id: 1,
    messages_seen: 96,
    signals_parsed: 51,
    created_at: new Date().toISOString(),
  },
]

export const ROUTES: Route[] = [
  {
    route_id: 1,
    channel_id: 3,
    account_id: 1,
    account_label: 'bingx-testnet',
    is_enabled: true,
    risk_profile_id: null,
    size_multiplier: '1',
    invert_side: false,
  },
]

/**
 * What a newly-added channel inherits, as `/defaults` serves it.
 *
 * Monitoring onto the demo account, which is the shape a fresh install has and
 * the one the routing control has to render correctly before anything else.
 */
export const DEFAULTS: OwnerDefaults = {
  default_channel_mode: 'monitoring',
  monitoring_account_id: 1,
  trading_account_id: null,
  default_risk_profile_id: 1,
  default_size_multiplier: '1',
  allow_parallel_same_symbol: false,
}

/** A client that never retries and never goes stale mid-test. */
export function testClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: false, staleTime: Infinity, refetchOnMount: false },
    },
  })
}

/**
 * What a test can replace.
 *
 * Most assertions are about layout and language and want the default world.
 * A few are about a *particular* state -- "no channel trades, so say plainly
 * that nothing reaches real money" -- and those have to be able to say so.
 */
export interface Seed {
  signals: Page<SignalSummary>
  accounts: Account[]
  channels: Channel[]
  dialogs: Dialog[]
  routes: Route[]
  profiles: RiskProfile[]
  ready: ReadyResponse
  notifications: NotificationPrefs
  defaults: OwnerDefaults
  me: Me
  adminUsers: AdminUser[]
  adminPlans: SubscriptionPlan[]
}

/**
 * The signed-in owner. `role` is what the admin sheet keys off, and the server
 * is the authority on it -- the same fact `AdminDep` re-checks per request.
 */
export const ME: Me = {
  owner: {
    id: 1,
    telegram_user_id: 123456789,
    first_name: 'Saeid',
    username: 'saeid',
    language: 'en',
    timezone: 'UTC',
    role: 'user',
    status: 'active',
  },
  entitlements: {
    status: 'active',
    period_end: new Date(Date.now() + 20 * 86_400_000).toISOString(),
    max_accounts: 2,
    max_channels: 10,
    can_trade: true,
    can_read: true,
    days_remaining: 20,
  },
}

export const ADMIN_ME: Me = {
  ...ME,
  owner: { ...ME.owner, id: 9, telegram_user_id: 8830977881, role: 'admin' },
}

export const ADMIN_USERS: AdminUser[] = [
  {
    owner: {
      id: 2,
      telegram_user_id: 555000111,
      first_name: 'Sara',
      username: 'sara',
      language: 'en',
      timezone: 'UTC',
      role: 'user',
      status: 'active',
    },
    subscription_status: null,
    subscription_end: null,
    plan_code: null,
    session_status: null,
  },
]

export const ADMIN_PLANS: SubscriptionPlan[] = [
  {
    id: 2,
    code: 'monthly',
    name_fa: 'Mahaneh',
    name_en: 'Monthly',
    duration_days: 30,
    price_usd: '29',
    max_accounts: 2,
    max_channels: 10,
    is_trial: false,
    is_active: true,
  },
]

/**
 * Render a screen with the server's answers already cached.
 *
 * Seeds every key a screen might ask for rather than only the one it does: a
 * test that has to say which endpoint its screen calls is a test that breaks
 * when that changes, which is a fact about the implementation and not about
 * what the test asserts.
 */
export function drawScreen(node: ReactNode, overrides: Partial<Seed> = {}) {
  const client = testClient()
  client.setQueryData(keys.trades(undefined), TRADES)
  client.setQueryData(keys.trades('open'), TRADES)
  client.setQueryData(keys.system, SYSTEM)
  client.setQueryData(keys.signals, overrides.signals ?? SIGNALS)
  client.setQueryData(enumKeys, ENUMS)
  client.setQueryData(keys.venues, VENUES)
  client.setQueryData(keys.accounts, overrides.accounts ?? ACCOUNTS)
  client.setQueryData(keys.channels, overrides.channels ?? CHANNELS)
  client.setQueryData(keys.dialogs, overrides.dialogs ?? DIALOGS)
  client.setQueryData(keys.routes, overrides.routes ?? ROUTES)
  client.setQueryData(keys.profiles, overrides.profiles ?? PROFILES)
  client.setQueryData(keys.riskTemplates, RISK_TEMPLATES)
  client.setQueryData(keys.ready, overrides.ready ?? READY)
  client.setQueryData(keys.notifications, overrides.notifications ?? NOTIFICATION_PREFS)
  client.setQueryData(keys.defaults, overrides.defaults ?? DEFAULTS)
  client.setQueryData(['me'], overrides.me ?? ME)
  client.setQueryData(['admin-users'], overrides.adminUsers ?? ADMIN_USERS)
  client.setQueryData(['admin-plans'], overrides.adminPlans ?? ADMIN_PLANS)
  for (const range of ['today', '7d', '30d', '90d']) {
    client.setQueryData(keys.report(range), REPORT)
  }

  // The client comes back with the render result so a test can push a *later*
  // answer into it. That is the only way to assert the thing the signals screen
  // got wrong for its whole life: it recomputed nothing when the query answered
  // again, so a signal arriving while the screen was open was invisible until
  // the Mini App was closed and reopened.
  return {
    ...render(
      <QueryClientProvider client={client}>
        <ToastProvider>{node}</ToastProvider>
      </QueryClientProvider>,
    ),
    client,
  }
}
