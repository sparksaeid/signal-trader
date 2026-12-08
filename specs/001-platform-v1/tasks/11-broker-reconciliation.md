# 11 - Broker reconciliation from the deal history

Short, feature-scoped tasks for the MT5 reconciliation batch. Each task is one
coherent change with a test; no task is a rewrite.

- [x] T1101 **Read the terminal's deals.** `sync_account` can carry
  `deals`/`deals_since`; the bridge queries `history_deals_get` with an end
  bound two days ahead so broker server time cannot hide the last hour.
- [x] T1102 **Book the venue's own close.** A deal with no client id becomes a
  filled `tp`, `sl` or `close` row linked to the leg it filled. Its profit and
  fee are stored as fills, and the trade's P&L comes from them.
- [x] T1103 **Match by position ticket.** `FillSnapshot.position_id` binds an
  execution to the trade that opened it; symbol and side are the fallback for
  venues that do not report a ticket.
- [x] T1104 **No duplicate adoption.** The claimed-ticket set includes closed
  and cancelled trades, so a close in flight cannot be adopted as a new trade.
- [x] T1105 **Do not settle an in-flight intent.** The reconciler leaves
  `intent` to the executor and only resolves `unknown` or a stale `submitting`
  row. The race cancelled trade 53 half a second before its fill.
- [x] T1106 **Reopen a cancelled entry that filled.** A live position is
  reopened and announced; a position already closed at the venue is booked and
  priced as the target or stop it was.
- [x] T1107 **The ordinary close message.** A full MT5 close is announced from
  the deal report when the stream never sent one, not only as a revision.
- [x] T1108 **Venue words and currency.** Generic labels say "venue"; the close
  payload carries the account's asset, so a broker says USD and not USDT.
- [x] T1109 **A close asks the terminal when the cache is stale.** A close
  issued seconds after an entry no longer answers "no position" from a
  heartbeat snapshot that has not caught up.

## Acceptance

- A broker stop or target closes as `sl` / `tp` with the venue's price and P&L,
  never as `reconciled` with zero.
- A cancelled entry that filled is reopened, priced and announced exactly once.
- A ticket is never attached to two trades.
- A manual close sends one ordinary close message with the account's currency.
- `ruff`, `mypy`, full `pytest`, Mini App typecheck/build and the frontend suite
  pass.

## Evidence

Live on Aron demo `300165`, 2026-12-08:

- Trade 41's XAUUSD target closed at `3775.00`, deal profit `+10.17`; it had
  been recorded as `reconciled` with `0`, and the pass corrected it to `tp`,
  `+10.17`, and sent `closed-revised:41`.
- Trade 45's EURUSD close was corrected from `-0.0000046` to the venue's
  `-0.46` gross and `0.36` fees.
- Trade 50 hit its broker stop: `sl`, `-0.51`, `0.22` fees, `sl_hit:50` and
  `closed:50` with currency `USD`.
- Trade 51 was closed by hand: `manual`, `+0.04`, `0.08` fees, one ordinary
  `closed:51` (no revision).
- Trade 53 was cancelled `0.2 s` before its fill, then its target hit. The pass
  reopened it, booked the target (`+0.24`, `0.08` fees), sent `late_fill:53`
  and `closed:53`.
- No duplicate trade was adopted after any close; the account finished with no
  open positions.
