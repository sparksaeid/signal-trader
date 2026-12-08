# Tasks 09 - Broker and exchange parity

**Feature**: `001-platform-v1` (v1.1 candidate)
**Requested by the owner**: 2026-12-04

The platform started as an exchange (BingX) product. MT5 is now a first-class
venue, but several paths still assume a crypto exchange: reconciliation matches
by symbol and side rather than by venue ticket, some reports and notifications
speak in USDT/VST, and several screens label an MT5 link as a WebSocket. The
owner asked for the exchange-era machinery to be implemented for the broker as
well, using SMART and MT SIGNAL TRADER as behavioural references where they
help. This file is the audit and delivery list for that work.

## Rules

- Both venues go through `ExchangeAdapter`. A branch on
  `exchange_code == "bingx"` in a shared path is a defect unless the branch is
  inside the adapter or a venue capability.
- Money stays `Decimal`; MT5 reports in the account currency (`USD` for Aron),
  not USDT.
- A broker position is identified by the venue's own ticket/order id, not only
  by `(symbol, side)`. Parallel positions on one symbol made the reconciler
  believe a closed trade was still held.
- A close has its own order/deal id. Reusing the position ticket collides with
  the entry order's unique id and rolls back the close.
- Never log or return a trading password, bridge token or Telegram session.

## Audit

- [ ] T901 Inventory every shared path that reads `exchange_code`, `USDT`,
  `VST`, `WebSocket`, `ccxt` or a BingX URL. Record the file, line and whether
  the branch is venue-specific.
- [ ] T902 Make the reconciler venue-aware: match open trades to positions by
  the entry order ticket when the adapter reports one; adopt an orphan position
  with its own trade; never infer "still held" from `(symbol, side)` alone.
- [ ] T903 Reconcile partial closes and close deals. A close's `exchange_order_id`
  must be the closing order/deal id, never the position ticket.
- [ ] T904 Make fills, daily statistics, fees, funding/swap and realized P&L
  read the adapter's own fields in the account currency. MT5 swap is not
  funding; do not label it as such.
- [ ] T905 Notifications and the outbox: account label, venue name, symbol
  display, ticket references, P&L currency and "stop on venue" wording for MT5.
- [ ] T906 Dashboard, reports, CSV and the bot: no BingX-only demo notice, no
  `VST` on an MT5 account, no "WebSocket" label for a bridge link.
- [ ] T907 Price/mark streams: an adapter without a websocket uses the polling
  mark feed; the dashboard must say "delayed/polled", not "live stream".
- [ ] T908 Account lifecycle: add, test, rotate and delete must expose only the
  actions the venue actually supports (MT5 has no API key to rotate).
- [ ] T909 Tests: contract tests run against both adapters; integration tests
  cover open, partial close, full close, restart with an open position, orphan
  adoption and a cancelled/rejected entry. The tests must not weaken the
  existing exchange coverage.
- [ ] T910 Document the parity matrix in `specs/001-platform-v1/contracts/` and
  update `verification.md` with the evidence.

## Live findings, 2026-12-05

The first live MT5 session exposed these concrete gaps. They are the first
things to fix, ahead of the broader audit.

- [x] T911 **Adoption loses protection.** Adopted positions now carry the venue
  ticket, `sl_price`, `take_profit` and `sl_confirmed`; `initial_sl_price` stays
  unset so the watchdog still knows the position is not ours to flatten.
- [x] T912 **A close is not the end of the position.** The reconciler matches a
  ticketed trade by `exchange_position_id`, asks the terminal for a fresh
  position list before closing a missing trade, and keeps a `(symbol, side)`
  fallback for venues that do not publish tickets.
- [ ] T913 **Pending orders after hours.** MT5 rejects a pending entry with
  `10018 Market closed`; the executor records a `failed` trade. Distinguish
  "venue closed, retry at open" from a real rejection, and do not lose the
  signal.
- [ ] T914 **Ping command volume.** The 3-second mark poll writes one
  `mt5_command` row per price request (11,906 rows in a few hours). Add a
  retention window for completed pings, or keep pings out of the command table.
- [ ] T915 **Close while closed.** `10018 Market closed` on a close is expected;
  the trade must stay open with its venue protection, not be marked failed.
- [ ] T916 **Order type naming.** A buy entry above the market became
  `stop_market`; a buy limit below the market should stay `limit`. Verify the
  planner's `entry_type` mapping for both sides and both sides of the market.
- [x] T917 **Pending acknowledgment.** A LIMIT/STOP entry was acknowledged as a
  fill, so the trade waited for a position the venue had not created. The adapter
  now returns OPEN with zero filled for pending requests, and a unit test pins it.
- [x] T918 **Cancel cannot verify an MT5 order.** `sync_account` now carries
  the terminal's resting orders and positions, and `fetch_order` /
  `find_order_by_client_id` answer from them. The Mini App cancel path was
  exercised on a resting EURUSD limit (ticket 47574780).
- [ ] T919 **Entry-only channel formats.** `#Buy 3717` / `#Sell 3820` with no
  symbol or stop are rejected as `no_side`/incomplete and never reach the feed
  under the old default. Add channel parser hints (symbol, default stop, entry
  numbers) or a clear rejection message, and keep the new Signals/Rejected/All
  feed switch so the owner can see what arrived.
- [x] T920 **One gates sheet, two venues.** The sheet now derives the venue from
  the account the channel routes to. A broker account shows lot sizing, a 1:500
  leverage ceiling, one target instead of the crypto ladder, and forex starter
  postures; an exchange account keeps the crypto postures. The executor forces
  `tp_count=1` for MT5 so a shared default profile cannot make the terminal
  hold a ladder it does not have.
- [x] T921 **Gold denied as "no entry price".** On 2026-12-07 the
  `XAUUSD - SELL NOW Entry 3788` signal (parsed 275, trade 30) was denied
  `no_entries` although it wrote its entry. The MT5 worker read the first tick
  of a just-selected symbol, `(0, 0, 0)`, as a price; the canonical crypto
  spelling also resolved to `XAUUSDT.` instead of `XAUUSD.`. The worker now
  retries for a positive tick, MT5 prefers base+USD over base+USDT, the adapter
  refuses a zero price, and a missing live price has its own `no_market_price`
  reason.
- [x] T922 **Every execution said `execution_error`.** After a manual MT5
  command advanced `max(seq)` past `mt5_link.next_seq`, every command insert
  hit `uq_mt5_command_link_id_seq`; reconciliation failed every 30 seconds and
  signal execution returned the generic `execution_error`. The allocator now
  reads `max(seq)` and takes the higher value, and the live counter was
  repaired. A repository test pins the out-of-band case.
- [x] T923 **A provider failure was permanent.** `FAILED` meant "retry when the
  provider is back", but the parse poller claims only `RECEIVED`, so the four
  signals that hit Gemini's 503 on 2026-12-08 were never read again. The parser
  now requeues recent failures once a minute for thirty minutes; `_persist`
  already replaces rather than accumulates, so a retry is safe.

## References

- SMART and MT SIGNAL TRADER: behavioural reference only. Do not copy code that
  carries a licence we cannot ship, and do not import their secrets or account
  data.
- `src/exchanges/port.py` is the contract; `src/trading/reconciler.py`,
  `fills.py`, `daily.py`, `notifications/` and `reporting/` are the first audit
  targets.
