"""What a trade currently is, recomputed from its orders rather than counted up.

Every path that learns something new about an order -- the entry acknowledgement,
a WebSocket event, a REST poll, the reconciler's sweep -- ends here, and all of
them do the same thing: write the new fact onto the order row, then **recompute
the trade from all of its rows**.

That is the whole design, and it is chosen over the obvious alternative
(``trade.filled_qty += event.amount``) for one reason: fills arrive twice.
A WebSocket event and the REST verification two seconds later describe the same
execution, and so does the reconciler's sweep after a restart. An increment
applied twice is a position that the database believes is double the size it is;
a recomputation applied twice gives the same answer both times.

The same argument makes the crash case boring. A process that dies between
writing the order and updating the trade leaves a trade whose numbers are stale
by exactly one order -- and the next recomputation, from any source, fixes it
without knowing that anything went wrong.

:func:`recompute` is pure. It takes rows and returns what the trade should say,
so every transition -- opening, scaling out, closing, and the difference between
being stopped and being stopped after the stop had trailed -- is testable with
values and no database.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal

from src.config.logging import get_logger
from src.db.base import utcnow
from src.db.models.order import ExchangeOrder, Fill
from src.db.models.trade import PositionLeg, Trade
from src.db.uow import UnitOfWork
from src.domain.enums import (
    ExitReason,
    LegKind,
    LegStatus,
    NotificationKind,
    OrderPurpose,
    OrderStatus,
    TradeStatus,
)
from src.domain.money import ZERO
from src.trading.daily import settle_day

log = get_logger(__name__)

#: Purposes whose fills *reduce* the position. Everything else adds to it.
CLOSING_PURPOSES = frozenset(
    {OrderPurpose.TP, OrderPurpose.SL, OrderPurpose.CLOSE, OrderPurpose.REDUCE}
)

#: The statuses this module is allowed to move a trade out of. Anything else --
#: ``emergency_closing``, ``protection_failed``, ``denied`` -- was set by a
#: deliberate decision somewhere else, and a recomputation must not quietly
#: undo it just because the arithmetic looks ordinary.
DERIVED_FROM: frozenset[TradeStatus] = frozenset(
    {
        TradeStatus.PENDING,
        TradeStatus.OPENING,
        TradeStatus.OPEN,
        TradeStatus.SCALING_OUT,
        TradeStatus.CLOSING,
        TradeStatus.RECONCILING,
    }
)


@dataclass(frozen=True, slots=True)
class TradeState:
    """What the rows say this trade is."""

    filled_qty: Decimal
    closed_qty: Decimal
    avg_entry_price: Decimal | None
    realized_pnl: Decimal
    fees_paid: Decimal
    status: TradeStatus
    exit_reason: ExitReason | None = None

    @property
    def remaining_qty(self) -> Decimal:
        return self.filled_qty - self.closed_qty

    @property
    def is_open(self) -> bool:
        return self.remaining_qty > ZERO


def recompute(
    trade: Trade,
    orders: Sequence[ExchangeOrder],
    fills: Sequence[Fill] = (),
) -> TradeState:
    """Derive the trade's numbers and status from its order and fill rows.

    Pure. The caller decides whether to write the result.
    """
    entries = [order for order in orders if order.purpose is OrderPurpose.ENTRY]
    closers = [order for order in orders if order.purpose in CLOSING_PURPOSES]

    # An adopted position has no entry orders of ours: it was opened in the
    # venue's own app and its size came from `fetch_positions`. Deriving the
    # quantity from rows that do not exist would zero it -- and a zeroed
    # quantity means `remaining_qty` is nothing, the watchdog stops seeing it,
    # and a close is refused as "already flat". Found on the demo account,
    # where the first recomputation after an adoption erased a live 0.35 BTC
    # position from the books.
    filled_qty = _sum(order.filled for order in entries) if entries else trade.filled_qty
    closed_qty = _sum(order.filled for order in closers)
    # A venue can report a closing fill fractionally above the entry total on a
    # rounding; the position cannot be more than fully closed, and a negative
    # remainder would fail the database CHECK rather than being noticed here.
    closed_qty = min(closed_qty, filled_qty)

    avg_entry = _weighted_average(entries) or trade.avg_entry_price
    fill_pnl = [fill.realized_pnl for fill in fills if fill.realized_pnl is not None]
    fill_fees = [fill.fee for fill in fills if fill.fee is not None]
    # An entry execution reports a P&L of zero, and a venue that returns only
    # that fill must not override the closing order rows with it. A genuine
    # scratch close is zero by both routes, so a non-zero figure is the only
    # one worth preferring.
    venue_pnl = _sum(fill_pnl) if any(value != ZERO for value in fill_pnl) else None
    venue_fees = _sum(fill_fees) if any(value != ZERO for value in fill_fees) else None
    return TradeState(
        filled_qty=filled_qty,
        closed_qty=closed_qty,
        avg_entry_price=avg_entry,
        # The venue's own figure when fill rows carry one, and otherwise the
        # arithmetic of our order rows. **Fill rows were never written on BingX**:
        # its trade stream does not echo our client order id, so every fill was
        # dropped as "not ours" -- and a closed ETH short that took two targets
        # and made ~290 VST was recorded with a realized P&L of 0 and no fees,
        # which is what every report and daily summary then showed. The order
        # rows had the fill price, quantity and fee all along.
        realized_pnl=(
            venue_pnl if venue_pnl is not None else _pnl_from_orders(trade, closers, avg_entry)
        ),
        fees_paid=venue_fees if venue_fees is not None else _sum(_fees(orders)),
        status=_status_for(trade, orders, filled_qty=filled_qty, closed_qty=closed_qty),
        exit_reason=(
            _exit_reason(trade, closers) if filled_qty > ZERO and closed_qty >= filled_qty else None
        ),
    )


def _status_for(
    trade: Trade,
    orders: Sequence[ExchangeOrder],
    *,
    filled_qty: Decimal,
    closed_qty: Decimal,
) -> TradeStatus:
    """The trade's status, from what its orders have actually done.

    Only ever derived for the statuses in :data:`DERIVED_FROM`. A trade someone
    put into ``emergency_closing`` stays there until that process finishes,
    however ordinary its arithmetic looks in the meantime.
    """
    if trade.status not in DERIVED_FROM:
        return trade.status

    if filled_qty <= ZERO:
        entries = [order for order in orders if order.purpose is OrderPurpose.ENTRY]
        if entries and all(order.status.is_terminal for order in entries):
            # Every entry order settled without filling anything. Which terminal
            # state they reached decides what this was: an order the venue
            # refused is a failure, one we cancelled is a cancellation.
            if any(order.status is OrderStatus.REJECTED for order in entries):
                return TradeStatus.FAILED
            return TradeStatus.CANCELLED
        return trade.status

    if closed_qty >= filled_qty:
        return TradeStatus.CLOSED
    if closed_qty > ZERO:
        return TradeStatus.SCALING_OUT
    return TradeStatus.OPEN


def _exit_reason(trade: Trade, closers: Sequence[ExchangeOrder]) -> ExitReason:
    """What finally closed the position: whichever kind of order closed the most.

    The distinction between ``sl`` and ``trailing_sl`` is made from the trade
    itself rather than from the order, because the order looks identical either
    way -- a stop that has been moved is still a stop. Reporting a trailed stop
    as a plain loss is how an equity curve stops matching the account.
    """
    by_purpose: dict[OrderPurpose, Decimal] = {}
    for order in closers:
        if order.filled > ZERO:
            by_purpose[order.purpose] = by_purpose.get(order.purpose, ZERO) + order.filled
    if not by_purpose:
        return ExitReason.RECONCILED

    purpose = max(by_purpose, key=lambda key: by_purpose[key])
    if purpose is OrderPurpose.TP:
        return ExitReason.TP
    if purpose is OrderPurpose.SL:
        moved = (
            trade.initial_sl_price is not None
            and trade.sl_price is not None
            and trade.sl_price != trade.initial_sl_price
        )
        return ExitReason.TRAILING_SL if moved else ExitReason.SL
    return ExitReason.MANUAL


def apply(trade: Trade, state: TradeState, *, now: dt.datetime | None = None) -> bool:
    """Write a recomputed state onto the trade. Returns whether anything moved.

    ``opened_at`` and ``closed_at`` are stamped once and never rewritten: they
    are when it *first* happened, and a later recomputation that moved nothing
    must not shift them forward.
    """
    now = now or utcnow()
    before = (trade.filled_qty, trade.closed_qty, trade.status, trade.avg_entry_price)

    trade.filled_qty = state.filled_qty
    trade.closed_qty = state.closed_qty
    if state.avg_entry_price is not None:
        trade.avg_entry_price = state.avg_entry_price
    if state.realized_pnl != ZERO:
        trade.realized_pnl = state.realized_pnl
    if state.fees_paid != ZERO:
        trade.fees_paid = state.fees_paid

    trade.status = state.status
    if state.filled_qty > ZERO and trade.opened_at is None:
        trade.opened_at = now
    if state.status is TradeStatus.CLOSED:
        if trade.closed_at is None:
            trade.closed_at = now
        if state.exit_reason is not None and trade.exit_reason is None:
            trade.exit_reason = state.exit_reason

    return before != (trade.filled_qty, trade.closed_qty, trade.status, trade.avg_entry_price)


def sync_legs(legs: Sequence[PositionLeg], orders: Sequence[ExchangeOrder]) -> list[PositionLeg]:
    """Move each leg's status and filled quantity to match its orders.

    Returns the legs that changed, so a caller can act on exactly the rungs that
    just filled -- which is what drives trailing. Matched on
    ``position_leg_id``, never on price: the MT reference matches a fill back to
    a rung by comparing prices to within 1e-6, which is an assumption a crypto
    fill does not survive.

    **A leg's orders accumulate across re-placements, and so does its planned
    quantity.** The stop that fires partially and is re-placed for the
    remainder, and the exit booked from the venue's own executions, both attach
    to the same SL leg -- trade 318's stop closed 23529, was re-placed for
    24780, and the venue closed that too: 48309 under a leg planned at 24780.
    The plan was stale, not the books, so the plan grows to what the leg's
    orders actually closed. Writing filled past planned anyway would trip the
    table's own CHECK and, inside the reconciler's transaction, kill the whole
    account sweep -- which is how three of the client's positions sat wedged
    for days while every sweep died on the same row.
    """
    changed: list[PositionLeg] = []
    for leg in legs:
        mine = [order for order in orders if order.position_leg_id == leg.id]
        if not mine:
            continue
        filled = _sum(order.filled for order in mine)
        if filled > leg.planned_qty:
            leg.planned_qty = filled
        status = leg.status
        if filled > ZERO and filled >= leg.planned_qty:
            status = LegStatus.FILLED
        elif any(order.status.is_live for order in mine):
            status = LegStatus.ACTIVE
        elif filled <= ZERO and all(order.status.is_terminal for order in mine):
            status = LegStatus.CANCELLED if leg.status is LegStatus.ACTIVE else leg.status

        if (filled, status) == (leg.filled_qty, leg.status):
            continue
        leg.filled_qty = filled
        if status is LegStatus.FILLED and leg.hit_at is None:
            leg.hit_at = utcnow()
        leg.status = status
        changed.append(leg)
    return changed


@dataclass(frozen=True, slots=True)
class RefreshResult:
    """What a recomputation found, as values rather than rows.

    ``filled_targets`` is what trailing reacts to, and it is a list of *indices*
    rather than of leg rows for the same reason everything else here is: the
    caller acts on it after the transaction has closed.
    """

    state: TradeState
    #: 1-based ladder indices of the take-profit rungs that filled just now.
    filled_targets: tuple[int, ...] = ()
    #: True when this recomputation changed the trade's own numbers or status.
    trade_moved: bool = False

    @property
    def status(self) -> TradeStatus:
        return self.state.status


async def refresh(uow: UnitOfWork, trade_id: int) -> RefreshResult | None:
    """Recompute one trade from its rows and write the result.

    The single entry point every fill-bearing path uses -- the entry
    acknowledgement, a stream event, a REST verification, the reconciler -- so
    "what does a fill do to a trade" has one answer rather than one per caller.
    """
    trade = await uow.trades.get(trade_id)
    if trade is None:
        return None

    orders = list(await uow.orders.for_trade(trade_id))
    fills = list(await uow.fills.for_trade(trade_id))
    state = recompute(trade, orders, fills)

    money = (trade.realized_pnl, trade.fees_paid)
    moved = apply(trade, state)
    if trade.status is TradeStatus.CLOSED and (
        moved or money != (trade.realized_pnl, trade.fees_paid)
    ):
        # The close, or a close whose P&L just changed. Not every recomputation
        # of a trade that closed last week -- only one that moved something.
        await settle_day(uow, trade)
    changed_legs = sync_legs(list(await uow.trades.legs(trade_id)), orders)
    filled_targets = tuple(leg.leg_index for leg in newly_filled_targets(changed_legs))
    await _announce_opened(uow, trade, state)
    if moved or changed_legs:
        log.info(
            "fills.trade_refreshed",
            trade_id=trade_id,
            status=state.status.value,
            filled=str(state.filled_qty),
            closed=str(state.closed_qty),
            avg_entry=str(state.avg_entry_price),
            legs_changed=[f"{leg.kind.value}{leg.leg_index}" for leg in changed_legs],
        )
    return RefreshResult(state=state, filled_targets=filled_targets, trade_moved=moved)


async def _announce_opened(uow: UnitOfWork, trade: Trade, state: TradeState) -> None:
    """Tell the owner the position is real, the first time it is.

    Enqueued here rather than in any one caller because every path that learns a
    fill ends in :func:`refresh` -- the entry acknowledgement, the stream, the
    REST verification, the reconciler -- and each of them opens a position on a
    venue that answers differently. Putting it in one of them would mean the
    message arrives on BingX and not on the next venue, or arrives thirty seconds
    late when the acknowledgement said nothing.

    Exactly once, by the same mechanism everything else here relies on: the
    dedupe key. This runs on every recomputation of every trade, and the partial
    unique index turns all but the first into a no-op.

    "Orders registered" is intent -- a size, a stop and a plan. This is the fact:
    the position exists, at this average price, for this quantity. They are
    different messages because on a limit entry they can be minutes apart, and
    because only one of them means money is at risk.

    An adopted position is deliberately excluded. ``initial_sl_price is None`` is
    how the watchdog recognises a position this system did not open, and the
    reconciler already says so in its own words; announcing it here as well would
    report a position the owner opened by hand in the venue's app as though we
    had opened it.
    """
    if state.status not in (TradeStatus.OPEN, TradeStatus.SCALING_OUT):
        return
    if state.filled_qty <= ZERO or trade.initial_sl_price is None:
        return

    await uow.outbox.enqueue(
        kind=NotificationKind.POSITION_OPENED,
        payload={
            "trade_id": int(trade.id),
            "symbol": trade.symbol,
            "side": trade.side.value,
            "qty": str(state.filled_qty),
            "avg_entry": str(state.avg_entry_price),
            "stop": str(trade.sl_price),
            "leverage": trade.leverage,
            "protected": bool(trade.sl_confirmed),
        },
        dedupe_key=f"opened:{trade.id}",
        correlation_id=trade.correlation_id,
    )


def newly_filled_targets(changed: Sequence[PositionLeg]) -> list[PositionLeg]:
    """The take-profit rungs that just filled -- what trailing reacts to."""
    return [leg for leg in changed if leg.kind is LegKind.TP and leg.status is LegStatus.FILLED]


def _weighted_average(orders: Sequence[ExchangeOrder]) -> Decimal | None:
    """The price the position was actually entered at.

    Used for break-even trailing, and it has to be the real fill rather than the
    signal's entry -- the MT reference is explicit about this, moving its stop
    to ``pos.execution_price``. A break-even stop placed at the price the channel
    named is not break-even on a position that filled somewhere else.
    """
    weighted = ZERO
    total = ZERO
    for order in orders:
        if order.filled > ZERO and order.avg_fill_price is not None:
            weighted += order.filled * order.avg_fill_price
            total += order.filled
    return weighted / total if total > ZERO else None


def _pnl_from_orders(
    trade: Trade, closers: Sequence[ExchangeOrder], avg_entry: Decimal | None
) -> Decimal:
    """Gross realized P&L from what the closing orders filled at.

    Gross, like the venue's figure: fees are carried separately in
    ``fees_paid``, and the reports subtract them. A closer with no fill price
    contributes nothing rather than a guess.
    """
    if avg_entry is None:
        return ZERO
    direction = Decimal(-1) if trade.side.value == "short" else Decimal(1)
    total = ZERO
    for order in closers:
        if order.filled > ZERO and order.avg_fill_price is not None:
            total += (order.avg_fill_price - avg_entry) * order.filled * direction
    return total


def _fees(orders: Sequence[ExchangeOrder]) -> Iterable[Decimal]:
    return (abs(order.fee) for order in orders if order.filled > ZERO and order.fee is not None)


def _sum(values: Iterable[Decimal]) -> Decimal:
    return sum(values, ZERO)


__all__ = [
    "CLOSING_PURPOSES",
    "DERIVED_FROM",
    "RefreshResult",
    "TradeState",
    "apply",
    "newly_filled_targets",
    "recompute",
    "refresh",
    "sync_legs",
]
