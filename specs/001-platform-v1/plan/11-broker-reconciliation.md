# Plan 11 - Broker reconciliation from the deal history

**Scope:** MT5 closes and the reconciler's order arms. No schema change; no new
service.

## Decisions

1. **The deal is the record of a broker close.** MT5 executes an attached stop
   or target as a deal, not as an order row of ours. `history_deals_get` is read
   with an end bound two days ahead because the terminal stamps deals in server
   time, which runs ahead of UTC.
2. **A position ticket binds an execution to a trade.** Symbol and side cannot:
   the same symbol can be traded twice in a day, and the second stop must not
   price the first.
3. **The venue's money wins.** A deal carries `profit`, `commission`, `swap` and
   the reason (4 stop, 5 target). Those become fill rows, and `recompute`
   prefers a non-zero venue figure over arithmetic that does not know a
   contract's size.
4. **A claimed ticket is never adopted twice.** The claim includes closed and
   cancelled rows: a close request is written before the venue fills it, and a
   sweep in that window still sees the position.
5. **An in-flight intent is not an unanswered order.** Only `unknown` (or a
   `submitting` row older than two minutes) is asked about; `intent` belongs to
   the executor. Asking early cancelled trade 53 half a second before its fill.
6. **A cancelled entry that filled is reopened.** If the position is still live,
   announce a late fill. If the deals already contain its close, book the close
   as the target or stop it was and price it.
7. **A full manual close on MT5 gets the ordinary close message.** The closer
   deliberately stays silent when nothing remains, waiting for the fill stream;
   MT5 has none, so the deal pass sends the message the stream would have sent.
8. **Words and currency follow the venue.** "Exchange" becomes "venue" in the
   generic labels, and the close payload carries the account's asset (USD on
   MT5) instead of a hard-coded USDT.

## Verification

`test_reconciler.py` (deal target, manual close, late fill, duplicate adoption,
intent race), `test_fills.py` (venue P&L, zero entry fill), full `pytest`,
`ruff`, `mypy`, then a live demo pass and the release qualification.
