"""The four things every order path does, written once.

Mint the row, move its status, apply the venue's answer, and tell live orders
from dead ones. The executor does them for entries, the bracket manager for
protective legs, the reconciler for orders it has just settled and the closer
for exits -- and every one of those is a place where a subtly different version
of "did that order land" would eventually disagree with the others.

The reference projects are the argument. One of them writes the exchange order
id into a single ``orders.order_no`` column from whichever leg reported last, so
after the first take-profit fills, the column no longer identifies the entry --
and that column is the only key its restart path has. The fix is not care; it is
having one function that writes an order row and one that updates it.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, TypeVar

from src.config.logging import get_logger
from src.db.base import utcnow
from src.db.models.order import ExchangeOrder
from src.db.models.trade import Trade
from src.db.uow import UnitOfWork, UnitOfWorkFactory
from src.domain.enums import LIVE_ORDER_STATUSES, OrderPurpose, OrderSide, OrderStatus, OrderType
from src.exchanges.errors import ExchangeError
from src.exchanges.port import ExchangeAdapter, OrderAck, make_client_order_id
from src.trading.fills import refresh

log = get_logger(__name__)

#: Statuses an order can hold before the venue has been asked about it. An order
#: in one of these is *ours to send*; anything else has already been sent.
UNSENT_STATUSES = frozenset({OrderStatus.INTENT})


@dataclass(frozen=True, slots=True)
class OrderFact:
    """One order row, read out into values.

    Rows do not leave the transaction that loaded them. A session that has
    rolled back -- which every read-only unit of work does on the way out --
    expires its instances, so the next attribute access either raises
    ``DetachedInstanceError`` or, if the session is still open, silently
    reloads from a *later* state than the one the decision was made against.

    So anything that outlives its transaction is one of these. It also makes
    the order-diffing pure, which is why the bracket manager's hardest logic
    can be tested without a database.
    """

    id: int
    client_order_id: str
    exchange_order_id: str | None
    purpose: OrderPurpose
    status: OrderStatus
    symbol: str
    amount: Decimal
    filled: Decimal
    trigger_price: Decimal | None
    position_leg_id: int | None
    exchange_account_id: int

    @classmethod
    def of(cls, row: ExchangeOrder) -> OrderFact:
        return cls(
            id=int(row.id),
            client_order_id=row.client_order_id,
            exchange_order_id=row.exchange_order_id,
            purpose=row.purpose,
            status=row.status,
            symbol=row.symbol,
            amount=row.amount,
            filled=row.filled,
            trigger_price=row.trigger_price,
            position_leg_id=row.position_leg_id,
            exchange_account_id=int(row.exchange_account_id),
        )

    @property
    def remaining(self) -> Decimal:
        return self.amount - self.filled


#: Either the row or its read-out form. Both carry the same attribute names, so
#: the predicates below work on whichever the caller happens to hold.
AnyOrder = ExchangeOrder | OrderFact

#: Preserves whichever of the two the caller passed in, so a filter over rows
#: returns rows and a filter over facts returns facts.
AnyOrderT = TypeVar("AnyOrderT", bound=AnyOrder)


def new_order_row(
    *,
    trade: Trade,
    purpose: OrderPurpose,
    leg: int,
    order_type: OrderType,
    side: OrderSide,
    amount: Decimal,
    price: Decimal | None = None,
    trigger_price: Decimal | None = None,
    reduce_only: bool = False,
    position_leg_id: int | None = None,
    request: dict[str, Any] | None = None,
) -> ExchangeOrder:
    """An ``intent`` row carrying the id the venue is about to be told to use.

    The nonce is what makes a *replacement* leg possible. When a stop is trailed
    the new order needs a new client id -- reusing the old one would collide with
    the unique constraint, and the constraint is there precisely so that a retry
    cannot become a second order.
    """
    return ExchangeOrder(
        trade_id=trade.id,
        position_leg_id=position_leg_id,
        exchange_account_id=trade.exchange_account_id,
        client_order_id=make_client_order_id(
            trade_id=trade.id, purpose=purpose, leg=leg, nonce=uuid.uuid4().hex[:8]
        ),
        symbol=trade.symbol,
        purpose=purpose,
        order_type=order_type,
        side=side,
        reduce_only=reduce_only,
        price=price,
        trigger_price=trigger_price,
        amount=amount,
        status=OrderStatus.INTENT,
        request_payload=request or {},
    )


async def mark_status(
    uow: UnitOfWork,
    *,
    exchange_account_id: int,
    client_order_id: str,
    status: OrderStatus,
    error: str = "",
) -> ExchangeOrder | None:
    """Move one order row to a new status."""
    order = await uow.orders.get_by_client_id(
        exchange_account_id=exchange_account_id, client_order_id=client_order_id
    )
    if order is None:  # pragma: no cover - callers commit the row first
        log.error("orders.row_missing", client_order_id=client_order_id)
        return None
    order.status = status
    if status is OrderStatus.SUBMITTING:
        order.submit_attempts += 1
    if error:
        order.error_message = error[:2000]
    if status.is_terminal:
        order.closed_at = utcnow()
    return order


def apply_ack(order: ExchangeOrder, ack: OrderAck) -> None:
    """Write what the venue said about an order onto its row.

    ``INTENT`` coming back from an adapter means "accepted, nothing more known",
    which is ``submitted`` here -- the row must never go *backwards* into the
    state that means we have not sent it yet.
    """
    order.exchange_order_id = ack.exchange_order_id
    order.status = OrderStatus.SUBMITTED if ack.status is OrderStatus.INTENT else ack.status
    order.filled = ack.filled
    if ack.average is not None:
        order.avg_fill_price = ack.average
    order.placed_at = ack.submitted_at or utcnow()
    order.response_payload = jsonable(ack.raw)
    if order.status.is_terminal:
        order.closed_at = utcnow()


async def verify_ack(
    uow_factory: UnitOfWorkFactory,
    *,
    adapter: ExchangeAdapter,
    account_id: int,
    trade_id: int,
    ack: OrderAck,
    symbol: str,
) -> bool:
    """Ask the venue what really happened, when the acknowledgement did not say.

    BingX answers ``createOrder`` without a fill quantity or an average price --
    for an entry *and* for a close. The order is filled, the position exists or
    has gone, and the acknowledgement carries none of it. Left at that the trade
    sits at ``opening`` with nothing filled, or at ``closing`` with nothing
    closed, until the reconciler notices up to thirty seconds later; in the
    first case that is the take-profit ladder arriving late, and in the second
    it is a trade that looks open when it is not.

    One REST read closes both. It is the rule the streams already follow -- the
    fast answer is applied and the authoritative one is asked for right behind
    it -- applied to the acknowledgement itself, and it costs nothing on the
    venues that answer properly because it is skipped when they do.

    Returns whether anything was learned.
    """
    if ack.filled > Decimal(0) or ack.status.is_terminal:
        return False
    try:
        snapshot = await adapter.fetch_order(
            symbol,
            client_order_id=ack.client_order_id,
            exchange_order_id=ack.exchange_order_id,
        )
    except ExchangeError as exc:
        # Not fatal, and not silent. The reconciler settles this order on its
        # next sweep; the only cost is arriving late.
        log.info(
            "orders.unverified",
            trade_id=trade_id,
            client_order_id=ack.client_order_id,
            error=str(exc),
        )
        return False

    if snapshot.filled <= Decimal(0) and not snapshot.status.is_terminal:
        return False

    async with uow_factory() as uow:
        order = await uow.orders.get_by_client_id(
            exchange_account_id=account_id, client_order_id=ack.client_order_id
        )
        if order is None:  # pragma: no cover - committed by the caller
            return False
        order.status = snapshot.status
        order.filled = snapshot.filled
        if snapshot.average is not None:
            order.avg_fill_price = snapshot.average
        await refresh(uow, trade_id)

    log.info(
        "orders.verified",
        trade_id=trade_id,
        client_order_id=ack.client_order_id,
        status=snapshot.status.value,
        filled=str(snapshot.filled),
        average=str(snapshot.average),
    )
    return True


def live(orders: Iterable[AnyOrderT], *purposes: OrderPurpose) -> list[AnyOrderT]:
    """Orders the venue could still fill, optionally narrowed to some purposes.

    ``SUBMITTING`` and ``UNKNOWN`` are **not** live here and that is deliberate:
    this function answers "what is definitely working for us right now", and an
    order whose fate we do not know must not be counted as protection. The
    reconciler is what turns an unknown into one answer or the other.
    """
    wanted = set(purposes)
    return [
        order
        for order in orders
        if order.status in LIVE_ORDER_STATUSES and (not wanted or order.purpose in wanted)
    ]


def sent(orders: Iterable[AnyOrderT], *purposes: OrderPurpose) -> list[AnyOrderT]:
    """Everything that has left the process and has not settled, unknowns included.

    The set the reconciler works from, and the set a caller must consult before
    placing a replacement -- an order in doubt is still an order that may fill.
    """
    wanted = set(purposes)
    return [
        order
        for order in orders
        if not order.status.is_terminal
        and order.status not in UNSENT_STATUSES
        and (not wanted or order.purpose in wanted)
    ]


def total_amount(orders: Sequence[AnyOrder]) -> Decimal:
    """How much quantity these orders hold between them."""
    return sum((order.remaining for order in orders), Decimal(0))


def jsonable(raw: Any) -> dict[str, Any] | None:
    """Venue payloads carry Decimals; JSONB does not."""
    if not isinstance(raw, dict):
        return None
    return {
        str(key): str(value) if isinstance(value, Decimal) else value for key, value in raw.items()
    }


__all__ = [
    "UNSENT_STATUSES",
    "AnyOrder",
    "OrderFact",
    "apply_ack",
    "jsonable",
    "live",
    "mark_status",
    "new_order_row",
    "sent",
    "total_amount",
    "verify_ack",
]
