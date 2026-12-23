# Changelog

All notable changes are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.4.16] - 2026-12-23

### Fixed

- An entry within the broker's `trade_stops_level` distance of the market is
  now shaped as a **market** order instead of a limit/stop that MT5 rejects
  with 10015 Invalid price. The live EURUSD/GBPUSD limits were 2 points from
  market against 5/10-point broker minimums. `SymbolSpec.min_stop_distance`
  carries `stops_level * point` from the synced snapshot and `shape_entry`
  converts near-market entries to market.

## [1.4.15] - 2026-12-23

### Fixed

- MT5 symbol aliases now map Nasdaq 100 signals (`NAS100`, `NASDAQ`, `USTEC`,
  `NDX100`, `US100`) to Aron's `NDXUSD.` and S&P 500 signals (`US500`,
  `SPX500`, `SPX`) to `SPXUSD.`. Signals 348-350 were denied `unknown_symbol`
  on live account 111344 although the account lists active `NDXUSD.`.

## [1.4.14] - 2026-12-22

### Fixed

- MT5 margin and notional now convert a non-USD quote through the broker's
  `tick_value / tick_size`. GBPJPY 0.01 lot required 2,068.80 USD of margin
  instead of about 12.80 at 1:100 because the yen price was treated as USD;
  USDJPY, AUDNZD and other non-USD-quoted symbols were wrong by the quote rate.
- The hidden 50% `max_margin_utilization_pct` is now editable on the gates
  sheet ("Margin utilization cap") and accepted by the risk-profile patch
  schema. Setting "hard risk ceiling" to 100% is a different setting; a $30.66
  balance still allowed only $15.33 of margin under the seeded 50% cap.
- The hosted agent writes `[Experts] Enabled=1` (AutoTrading) and
  `AllowDllImport=1` into a cloned MT5 prefix's `common.ini` before starting
  the terminal. The template lacked the section, so live account 111344
  rejected orders with retcode 10027 "AutoTrading disabled by client".

## [1.4.13] - 2026-12-15

### Fixed

- The MT5 worker now requires `terminal_info().connected` and a matching
  `account_info` before attaching to a running terminal. Account `111344` kept
  a cached login/server after the agent restart while the terminal was not
  authorized; the worker skipped the credential login, reported the link
  connected and served a stale cached XAUUSD price while EURUSD/GBPUSD had no
  ticks. It now falls through to the credential login and fails instead of
  reporting a dead terminal as connected.
- Heartbeats and ping diagnostics report the terminal's real `connected` state,
  so a disconnected terminal marks the link degraded and a ping returns
  `terminal_disconnected` instead of waiting for a quote.

## [1.4.12] - 2026-12-15

### Fixed

- The MT5 worker now selects a symbol **before** asking the terminal for its
  `symbol_info`, and retries selection while waiting for the first tick. On the
  live account `111344`, EURUSD and GBPUSD (like USDCAD/GBPNZD before them)
  resolved from the broker list but returned `no_market_price`; a symbol outside
  Market Watch could have no info yet, so the worker returned before selecting
  it and never subscribed the feed.
- A null ping now reports why there was no quote (`symbol_missing`,
  `symbol_disabled`, `not_selected`, `no_quote`) with visibility, trade mode and
  terminal connection, instead of an unexplained null price.

## [1.4.11] - 2026-12-14

### Fixed

- A symbol the live account has no quote for is now denied **`no_market_price`**
  once, with the "broker returned no live price for this symbol" sentence. The
  USD 10.66 account 111344 streams `XAUUSD` but returns nothing for `USDCAD.` and
  `GBPNZD.`; those signals were retried every few seconds as "the exchange did
  not respond / the bridge did not return a price". A bridge outage remains an
  unavailable error; a no-quote answer is a denial.

## [1.4.10] - 2026-12-14

### Fixed

- A broker symbol this account cannot trade (MT5 `trade_mode` disabled or
  close-only) is excluded from resolution and refused `unknown_symbol` rather
  than sent to a price request that returns "the bridge did not return a price".
- The bridge `ping` returns the terminal's `trade_tick_value` once the symbol has
  a quote; the adapter applies it to the symbol spec and the executor re-reads
  the spec after fetching the price. A non-USD active symbol (GBPNZD) no longer
  sizes on a stale zero tick value.
- Removed the select-all-symbols pass at sync, which could overload the live
  terminal's Market Watch. The worker selects a symbol on demand and waits 15
  seconds for its first quote.

## [1.4.9] - 2026-12-14

### Fixed

- `US30` no longer silently maps to `US30YTBond.` (the 30-year Treasury bond) on
  a live broker that does not list the index. Bare bases are exact-only in the
  symbol resolver; `US30` is refused as `unknown_symbol` instead of sending a
  price request to the bond and reporting "the bridge did not return a price".
- The MT5 worker selects a symbol unconditionally and waits 15 seconds (was 5)
  for its first quote. `USDCAD.` and `GBPNZD.` on the live account were not in
  Market Watch and had no tick within the old window; the sync now selects every
  symbol and refreshes its tick value, so those signals read a price and are
  sized or refused for the real size/margin reason.

## [1.4.8] - 2026-12-14

### Fixed

- A valid stop is no longer reported as **on the wrong side** when the live
  MT5 symbol reports `tick_value = 0`. Aron's live `XAUUSD.` did; sizing divided
  by a zero per-tick value and raised `invalid_stop`, while the signal's stop
  was 3684 against a 3694 entry. For a USD-quoted symbol the tick value now
  falls back to `contract_size * tick_size` (100 × 0.01 = 1.0). If the venue
  truly reports no usable tick value, the denial is `tick_value_missing` with
  its own sentence, not a wrong-side stop.

## [1.4.7] - 2026-12-14

### Fixed

- A funded MT5 account no longer reports **no balance** when the terminal has
  not populated equity. The real Aron account read balance `10.66` with equity
  `0` and free margin `0`; trades 146 and 147 were denied `no_balance`. With no
  positions open, the balance is the settled cash and is used for equity/free;
  with a position open, the venue's zero is kept rather than hidden.
- The channel gates sheet opens **Advanced** by default, so the daily loss cap
  and the notional cap are visible when editing a channel's rules instead of
  sitting behind a collapsed section.

## [1.4.6] - 2026-12-14

### Fixed

- Each open position keeps its **own** live P&L. The mark cache, the price
  frames and the Mini App price store were keyed by symbol, so two positions in
  one symbol (the two EURAUD and two GBPJPY on Aron Demo) showed whichever one
  the poll processed last. They are keyed by trade id; a symbol fallback
  remains for a cold start.
- The take-profit ladder can be reduced to a **single** target. The server and
  the database already allowed one; the editor stopped at two.

### Verified

- The daily loss cap is in the **Advanced** gates for a broker account, beside
  the stop-out count. A regression test now holds it there.

## [1.4.5] - 2026-12-14

### Fixed

- A denied MT5 trade's card reads the broker's instrument (`XAUUSD`,
  `WTIUSD`, `US30`) instead of the exchange pair (`XAU/USDT`), and the denial
  sentence is venue-neutral and uses the same spelling.
- MT5 open P&L now uses the venue's own `profit`. The mark poll re-derived it
  from price × contracts, but MT5 reports lots, so a `+3.15` EURUSD position
  rendered as `0.0000315` and the card read `0.00`. BingX keeps the
  last-price derivation.

## [1.4.4] - 2026-12-14

### Fixed

- A newly connected hosted MT5 account now syncs the broker's **full** symbol
  list. The worker filtered it against the canonical allow-list (`EURUSD`,
  `XAUUSD`), which dropped every suffixed Aron name (`EURUSD.`, `WTIUSD.`) and
  persisted an empty snapshot; every signal was then denied `unknown_symbol`.
  The adapter also refuses an empty sync, retries a missing spec once, and maps
  `USOIL` / `WTI` to the broker's `WTIUSD`.
- Broker cards no longer render the internal `:USDT` suffix when a trade was
  denied before it reached the venue; the denial sentence drops it too.
- With the specs loaded, the mark poll can publish the venue's unrealized P&L
  for open MT5 positions. The dashboard's headline P&L remains realized-only;
  open P&L is the separate figure.

## [1.4.3] - 2026-12-12

### Fixed

- A newly connected hosted MT5 account no longer shows **$0** while the venue
  holds a balance. The first heartbeat can report a zeroed account before the
  broker's state arrives; the sampler now corrects that zero inside the same
  five-minute bucket, so the card shows the funded balance on the next heartbeat
  and the curve gains no false zero.

## [1.4.2] - 2026-12-12

### Fixed

- Adding a hosted MT5 account no longer waits 150 seconds and then answers with
  a generic conflict when the bridge host is full. The agent reports
  `host_capacity_reached` for a link it cannot admit, the add-account wait stops
  as soon as the bridge has given a final answer, and the Mini App shows a
  Persian sentence naming the host limit.
- A refused MT5 login now carries the broker's reason from the worker into the
  account failure instead of leaving it in `worker.log`. The reason is redacted
  against the trading password before it is sent and is never returned with
  credentials.

## [1.4.1] - 2026-12-10

### Fixed

- Signal cards show the symbol in the **routed venue's** spelling. A broker
  signal read `XAU/USDT:USDT`; it now reads `XAUUSD`, and `EUR/USDT:USDT` reads
  `EURUSD`. A crypto card reads `BTC/USDT` without the internal ccxt settle
  suffix. A card with no trade uses the channel's enabled routes to choose the
  spelling; a mixed or unknown route falls back to the pair.
- The signals API carries `symbol_display` beside the canonical `symbol`, so
  filters keep using the canonical form while the card reads the venue's.

## [1.4.0] - 2026-12-09

### Added

- A signal that carries no stop or no target gets the profile's default instead
  of being refused or opened naked. Crypto venues use a percentage
  (`default_sl_pct`, `default_tp_pct`); a broker uses pips
  (`default_sl_pips`, `default_tp_pips`) and the symbol's own pip size. Both
  pairs are in the gates sheet under Advanced, and only the routed venue's pair
  is shown.
- The parser no longer refuses a signal with no stop. The planner supplies the
  owner's default and says which one in the registration warning, so a channel
  that drew its stop on a chart can finally trade.
- A malformed model price -- a JSON number instead of a decimal string -- is
  refused as `bad_price` instead of being silently dropped and then re-read as
  "no stop".

### Changed

- The fallback stop is measured from the entry the order will actually fill at
  (the worst rung of a ladder), not from the mark. A long limit below the market
  with a stop 2% under the mark used to open beyond its own stop.
- `use_signal_tp` is now honoured: off replaces the channel's targets with the
  profile's default target.
- Migration `d1f2a3b4c5e6` adds `default_tp_pct`, `default_sl_pips` and
  `default_tp_pips`; all four starter templates set them.

### Operations

- Per the owner's explicit instruction on 2026-12-09, `TRADING__LIVE_ENABLED` is
  on, the tenant is armed, and `trading_enabled` / `production_ready` are true.
  The connected account is the Aron demo; the restore exercise and a live-money
  session remain open and are recorded in `verification.md`.

## [1.3.0] - 2026-12-09

### Added

- The gates sheet has an "enter with no target" switch in Advanced. It is off
  by default: a signal whose price has already passed every target is refused,
  with a reason that names the price and says the option exists. Turned on, such
  a signal opens stop-only with the usual warning. The profile field is
  `enter_without_target`.

### Changed

- v1.2.3 opened a fully passed ladder stop-only unconditionally. It is now the
  profile's choice, and the safe default is to refuse. The partial-pass pruning
  is unchanged: a signal with some targets still ahead is taken for those.

## [1.2.3] - 2026-12-09

### Fixed

- Every take-profit rung announces itself. Earlier rungs on MT5 are closed by
  the target manager at market, and that close marked the leg filled but never
  sent "target hit" or ran the rung's trailing rule. A three-target XAUUSD trade
  reported only TP3 on 2026-12-09, while TP1 and TP2 had filled 26 and 5 minutes
  earlier and the stop never moved from its original level.
- A take-profit that closes the whole position no longer moves the stop to the
  previous rung. Trade 57 moved its stop to TP2 after TP3 had already closed the
  position, and sent a trailing message about a trade that no longer existed.
  The trailing engine now refuses to touch a flat or closed trade.
- A trailing or manual stop move on MT5 now reaches the broker. The bracket
  skipped one-TP venues entirely, so the trade row moved and the position's
  stop did not: trade 62's row said `1.08661` while the broker still held
  `1.08770`. The stop and the attached take-profit are amended in one request,
  so moving the stop cannot clear the target.
- A signal whose first target is already behind the market is no longer
  refused. The planner drops the rungs the entry has passed and keeps the ones
  still ahead, so a signal that reached TP1 can still be taken for TP2/TP3. If
  every target is behind the entry, the position runs to its stop and the
  registration warning says so. This was the barrier the owner asked to take
  off on 2026-12-09.

## [1.2.2] - 2026-12-08

### Fixed

- A broker stop or target closes as `sl` / `tp` with the venue's own price and
  P&L, not as "settled against the exchange" with zero. MT5 reports the close as
  a deal; the bridge asked for deals in a window that its server time pushed
  out, so every recent execution was hidden. Trade 41's `+10.17` target was
  recorded as a reconciled close with `0` and is now corrected.
- Our own broker closes are priced from the same deals. A `0.05`-lot EURUSD
  close booked `-0.0000046` because the order arithmetic did not know a
  contract's size; it now books the venue's `-0.46` gross and `0.36` fees.
- Executions are matched to a trade by its position ticket, not by symbol and
  side, so a second trade on the same symbol cannot price the first.
- A position ticket that any trade has claimed, closed ones included, is never
  adopted as a second trade. Trade 46 was trade 45's own remainder adopted a
  second later.
- The reconciler no longer settles an `intent` order as "never placed" while the
  request is still in flight. Trade 53 was cancelled 0.2 seconds before its
  fill; a cancelled entry that actually filled is reopened, announced and
  priced, including a target that closed before the sweep saw it.
- A full manual close on MT5 sends the ordinary close message instead of only a
  "corrected" one, and a close issued seconds after an entry asks the terminal
  rather than trusting a heartbeat snapshot that has not caught up.
- Close messages carry the account's asset (USD on the broker), and generic
  labels and denial explanations say "venue" rather than "exchange" for a
  broker.

## [1.2.1] - 2026-12-08

### Added

- MT5 reads the full take-profit ladder again. The broker holds the last target
  on the position; the bot closes the earlier targets at market as they are
  reached. The target-shares editor is back on the broker gates sheet.

### Changed

- MT5 sizing uses a forex cost buffer of 0.3 bps commission a side plus 0.5 bps
  slippage (1.1 bps total). The first attempt at 1 + 2 bps is still 4.3 pips on
  EURUSD and made a 1.8-pip stop look like six pips of risk.

## [1.2.0] - 2026-12-08

### Added

- The add-channel picker has a search box that filters by channel name or
  `@username`, so a 200-channel account does not have to scroll.
- The gates sheet keeps the day-to-day rules on the first screen and puts the
  rarely changed caps, entry mode, expiry and margin behaviour behind one
  Advanced disclosure.

### Changed

- The gates follow the account's venue: a broker sizes a fixed quantity in
  lots from `0.01` with a `0.01` step, and leverage rows are hidden because the
  broker sets leverage on the account. MT5 sizing uses the account leverage
  from the heartbeat; crypto keeps its per-symbol leverage.
- Switching risk mode seeds a venue-sized value instead of carrying `5%` into
  `5 lots`. The hard risk ceiling is hidden in percent mode, where it follows
  the risk per trade.

### Fixed

- A total-position-cap refusal now says what the new trade would add, not only
  what is already open, so "0 of 500" is no longer a dead end.
- An entry-only `#Buy 3774` was parsed as a coin called `BUY` (`BUY/USDT:USDT`).
  Direction words are now rejected as `no_symbol`.
- A `below_min_notional` refusal now says what the broker's smallest order would
  risk and what the trade's budget is, instead of leaving the owner with a dead
  end on a small account.

## [1.1.1] - 2026-12-08

### Fixed

- A signal that arrived while the model was unreachable was marked `failed`
  and never read again: the parse poller claims only `received`. Recent
  infrastructure failures are now requeued once a minute for thirty minutes, so
  a transient 503 no longer costs a trade.
- MT5 commands could collide on `(link_id, seq)` after a row was written out of
  band, turning every reconcile and every execution into a 500 and leaving the
  Signals tab with `execution_error`. The allocator now takes the higher of
  `mt5_link.next_seq` and `max(seq) + 1`, so it heals instead of staying stuck.
- A gold signal that wrote `Entry: 3788` was denied as "no entry price" while
  the market was open. The MT5 worker read the first tick of a just-selected
  symbol — `(0, 0, 0)` until its feed starts — as a real quote, and the broker
  listed both `XAUUSD.` and `XAUUSDT.` so the canonical crypto spelling picked
  the synthetic. The worker now waits for a positive tick, MT5 prefers the
  broker's USD symbol, and a missing live price has its own denial reason.
- A signal from a disabled channel showed `?` as its channel name. The title
  lookup listed only enabled channels, so every card from a channel that was
  temporarily switched off fell back to the placeholder. Signals from it are
  still in the feed; naming the channel does not enable it.

### Changed

- The repository is public so GitHub Actions runs without a paid plan. `NOTICE`
  now says that visibility is not a license; the source remains proprietary.

## [1.1.0] - 2026-12-07

### Added

- The signals tab can switch between accepted signals, rejected/incomplete
  messages and the full feed, so a channel post that the parser refused is
  visible with its reason instead of disappearing.
- The gates sheet follows the account it routes to. A broker account sizes a
  fixed quantity in lots, offers the broker's leverage ceiling, hides the
  crypto take-profit ladder and gets forex starter postures; an exchange
  account keeps the crypto ladder and its own templates. MT5 execution always
  carries one take-profit, whatever the profile says.

### Fixed

- A LIMIT/STOP MT5 entry was acknowledged as a fill, so the trade waited for a
  position the venue had not created and the reconciler closed it. The adapter
  now returns OPEN with zero filled for pending requests.
- MT5 reconciliation matches a trade by its venue position ticket, keeps the
  venue's SL/TP on an adopted position, and asks the terminal for a fresh
  position list before closing a trade it cannot see.
- The Mini App cancel path verifies a resting MT5 order through `sync_account`
  before cancelling it, and the bridge result schema accepts the orders and
  positions that answer carries.

## [1.0.1] - 2026-12-05

### Fixed

- A new tenant had no default risk profile, so the gates sheet had rules to
  render but no row to read or save. First sign-in now seeds the conservative
  profile.
- A Telegram session connected after its tenant runtime had started was never
  picked up: the Mini App showed a connected phone while the channel picker
  answered `telegram_not_running`. Login and reconcile now start the listener
  and wait for it to be ready.
- The live MT5 balance never reached the dashboard: it came only from
  `balance_snapshot`, which the BingX path wrote and the bridge path did not.
  The bridge heartbeat now records one sample every five minutes, so the
  dashboard and account sheet show the hosted account.
- The MT5 account sheet used API-key language and actions. It now shows the
  bridge status and an encrypted-password row, and offers no key test or
  rotation. Deleting the account remains, with its two-step confirmation.
- Settings access rows named "Manage" opened an add-only sheet or did nothing.
  They now move to the section they name, clear of the floating header.
- The subscription card printed `Monthly · 3686` for the owner's unlimited
  plan. It now shows the localized plan name, no day count for unlimited, a
  Persian status and a Jalali renewal date. Admin plan rows are localized too.
- A hosted MT5 demo was labelled `VST` and carried BingX's demo-market notice.
  It now reads `USD`, and the notice is BingX-only.
- The readiness headline said "Everything is ready" while onboarding was
  incomplete; it now says "The system is ready", which is what the nine checks
  actually cover.
- The hosted MT5 terminal's AutoTrading was off, so every order returned
  `10027 AutoTrading disabled by client`. It is enabled in the hosted prefix and
  in the template.
- The bridge request model forbade the worker's nested `result`, so every open
  result was a 422: the order could fill while the core timed out and cancelled
  the trade. The model accepts and stores the terminal's own answer now.
- MT5 signal symbols are canonicalised as ccxt pairs (`EUR/USD:USDT`), while
  Aron publishes `EURUSD.`. The adapter resolves base+quote/base+USD/bare-base
  candidates and sends the broker's exact name, suffix included.
- An MT5 close reused the entry position's ticket and looked for the closing
  side, so the unique order index rejected it and the close rolled back. A close
  now carries its own deal/order id and the position's side.

## [1.0.0] - 2026-12-03

The first product release: one deployment serves many subscribers, each with
their own Telegram account, channels, BingX or MetaTrader 5 accounts and risk
rules. `trading_enabled` and `production_ready` stay false until the manual
demo gates in `specs/001-platform-v1/verification.md` have evidence.

### Added

- Multi-tenant identity: an `owner` row per subscriber, repository-enforced
  isolation, admin roles and audited admin actions.
- Subscription catalog (trial, monthly, quarterly), entitlements computed from
  the clock, and a reaper that records expiry once.
- A billing gate that blocks new entries only; protective orders and closing
  stay ungated.
- Per-user Telegram login (phone, code, optional 2FA), encrypted Telethon
  sessions, one listener per active tenant and channel discovery.
- Hosted MetaTrader 5 execution: encrypted trading password with row-bound
  AAD, a provisioning/command/result/heartbeat bridge API, a Wine agent and a
  `MetaTrader5` worker. No EA on the subscriber's machine.
- BingX execution through ccxt, unchanged in its Decimal and venue-stop rules.
- MT5 lot sizing from the broker's tick value, with safety rounding and a
  below-minimum denial.
- Account & Access panel in the Mini App: subscription, Telegram, channels,
  MT5 and an admin sheet for grants, suspensions and payments. Persian-first,
  RTL, same five tabs and visual language as the source product.
- Per-owner WebSocket hub, per-tenant notification outbox routing, tenant
  runtime and supervisor.
- Docker/Compose, CI (backend, frontend, migration, image), Makefile, seed and
  healthcheck scripts, Windows and Linux deploy assets.
- Tests for entitlements, MT5 sizing, hub isolation, the subscription gate,
  the bridge protocol, admin routes and the Telegram login state machine.

### Fixed

- Admin requests used two units of work; the read one unwound last and rolled
  back the committed write. They now share one transaction, and a grant is
  visible to the tenant's next request.
- `PaymentCreate.method` defaulted to `MANUAL` while the enum spells `manual`,
  so a payment without an explicit method was a 422. The default is `manual`
  and the route is covered.
- Enum CHECK constraints in the multi-tenant migration were double-prefixed
  (`ck_owner_ck_owner_role`) because they carried the final name through the
  naming convention. They now use the short name and match the models.
- The Trade model now declares the `entry_seq >= 1` constraint the database
  already enforced.
- The Mini App no longer offers `mt5` in the API-key account sheet; the hosted
  MT5 form is the only path and takes login, password and server.

### Removed

- The per-user EA architecture, its download endpoint and its bridge token
  columns. MetaAPI is the planned v1.1 scale-out path, not a v1 dependency.
- Source-project residue: worktrees, local workspace metadata and the old
  single-owner environment file.
