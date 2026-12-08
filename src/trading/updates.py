"""What happens when an order changes, wherever we heard about it.

Three sources tell this system that an order moved: the WebSocket, the REST
verification that follows a couple of seconds behind it, and the reconciler's
sweep. They deliver the same facts in a different order, at different times, and
routinely more than once. So there is one function that applies an order update
and one that applies a fill, and every source calls them.

**WebSocket is the fast path; REST is the truth.** A stream event is applied
immediately because latency on a fill matters, and a light task re-reads that
one order over REST shortly afterwards. Both go through here, both are
idempotent, and the second one silently corrects the first if they disagree.

**Nothing is counted; everything is recomputed.** The update writes the new fact
onto the order row and :func:`src.trading.fills.refresh` derives the trade from
all of its rows. Delivering the same fill twice therefore produces the same
answer twice, which is what makes "at least once" delivery safe to build on.

**Reacting is separate from recording, and happens after the commit.** The
database is made consistent first, in one transaction. Only then does anything
place an order -- the bracket re-sized to what filled, the stop trailed because
a target was hit. Doing it the other way round means a network call inside a
transaction, and a transaction held open across a network call.

Orders this system did not place are ignored. An owner who opened a position by
hand in the venue's own app has not asked us to manage it, and the reconciler is
the only thing allowed to have an opinion about it.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from src.config.logging import get_logger
from src.db.base import utcnow
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import NotificationKind, OrderPurpose, TradeStatus
from src.exchanges.models import FillSnapshot, OrderSnapshot
from src.exchanges.port import is_ours
from src.trading.bracket import BracketManager
from src.trading.fills import refresh
from src.trading.orders import jsonable
from src.trading.trailing import TrailingEngine

log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class UpdateResult:
    """What one update did. Empty when the order was not ours."""

    trade_id: int | None = None
    status: TradeStatus | None = None
    purpose: OrderPurpose | None = None
    filled_targets: tuple[int, ...] = ()
    changed: bool = False
    #: More of the order filled than before. A stop *changing* is not a stop
    #: *firing*: replacing it after a partial close cancels the old order, and
    #: that cancellation was announced to the owner as "stop-loss hit" -- with
    #: a dedupe key that would then have swallowed the real one.
    filled_more: bool = False

    @property
    def recognised(self) -> bool:
        return self.trade_id is not None


class OrderUpdates:
    """Applies an order or fill update, then lets the position react to it."""

    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        brackets: BracketManager,
        trailing: TrailingEngine,
    ) -> None:
        self._uow = uow_factory
        self._brackets = brackets
        self._trailing = trailing

    # ------------------------------------------------------------------ api

    async def on_order(self, account_id: int, snapshot: OrderSnapshot) -> UpdateResult:
        """One order changed on the venue. Record it, then react."""
        if not is_ours(snapshot.client_order_id):
            return UpdateResult()

        result = await self._record_order(account_id, snapshot)
        if not result.recognised or not result.changed:
            return result
        await self._react(result)
        return result

    async def react(self, result: UpdateResult) -> None:
        """Let a position react to a change recorded somewhere else.

        For the reconciler, which books a close the venue made on its own --
        the stop attached to the entry, a close in the venue's app -- and then
        needs the same consequences a stream event would have had: the
        announcement, the bracket taken off, the day re-summed.
        """
        if result.recognised:
            await self._react(result)

    async def on_fill(self, account_id: int, snapshot: FillSnapshot) -> UpdateResult:
        """One execution. Stored once however many times it is delivered."""
        if not is_ours(snapshot.client_order_id):
            return UpdateResult()
        return await self._record_fill(account_id, snapshot)

    # ------------------------------------------------------------- recording

    async def _record_order(self, account_id: int, snapshot: OrderSnapshot) -> UpdateResult:
        async with self._uow() as uow:
            order = await uow.orders.get_by_client_id(
                exchange_account_id=account_id,
                client_order_id=snapshot.client_order_id or "",
            )
            if order is None:
                # Ours by prefix, unknown by row. That is the reconciler's
                # problem -- it is the only thing entitled to cancel an orphan --
                # and it must not be solved here by inventing a row.
                log.info(
                    "updates.unknown_order",
                    account_id=account_id,
                    client_order_id=snapshot.client_order_id,
                    status=snapshot.status.value,
                )
                return UpdateResult()

            before = (order.status, order.filled)
            if order.status.is_terminal and not snapshot.status.is_terminal:
                # A late event about an order that has already settled. Applying
                # it would resurrect a closed order and the trade would be
                # recomputed from a state the venue has moved on from.
                return UpdateResult(trade_id=int(order.trade_id), purpose=order.purpose)

            order.status = snapshot.status
            order.filled = snapshot.filled
            if snapshot.average is not None:
                order.avg_fill_price = snapshot.average
            if snapshot.exchange_order_id is not None:
                order.exchange_order_id = snapshot.exchange_order_id
            if snapshot.fee is not None:
                order.fee = snapshot.fee
                order.fee_currency = snapshot.fee_currency
            if snapshot.status.is_terminal and order.closed_at is None:
                order.closed_at = utcnow()
            order.response_payload = jsonable(snapshot.raw) or order.response_payload

            trade_id = int(order.trade_id)
            purpose = order.purpose
            changed = before != (order.status, order.filled)
            filled_more = order.filled > before[1]
            found = await refresh(uow, trade_id) if changed else None

        return UpdateResult(
            trade_id=trade_id,
            status=found.status if found is not None else None,
            purpose=purpose,
            filled_targets=found.filled_targets if found is not None else (),
            changed=changed,
            filled_more=filled_more,
        )

    async def _record_fill(self, account_id: int, snapshot: FillSnapshot) -> UpdateResult:
        async with self._uow() as uow:
            order = await uow.orders.get_by_client_id(
                exchange_account_id=account_id,
                client_order_id=snapshot.client_order_id or "",
            )
            if order is None:
                return UpdateResult()

            stored = await uow.fills.ingest(
                exchange_account_id=account_id,
                exchange_order_id_fk=order.id,
                trade_id=order.trade_id,
                exchange_trade_id=snapshot.exchange_trade_id,
                symbol=snapshot.symbol,
                price=snapshot.price,
                qty=snapshot.amount,
                fee=snapshot.fee,
                fee_currency=snapshot.fee_currency,
                is_maker=snapshot.is_maker,
                realized_pnl=snapshot.realized_pnl,
                traded_at=snapshot.timestamp,
            )
            if stored is None:
                # Already known. The unique index made the duplicate a no-op, so
                # no caller has to remember to deduplicate -- which is the whole
                # reason it is a constraint rather than a convention.
                return UpdateResult(trade_id=int(order.trade_id), purpose=order.purpose)

            trade_id = int(order.trade_id)
            purpose = order.purpose
            found = await refresh(uow, trade_id)

        return UpdateResult(
            trade_id=trade_id,
            status=found.status if found is not None else None,
            purpose=purpose,
            filled_targets=found.filled_targets if found is not None else (),
            changed=True,
            filled_more=True,
        )

    # -------------------------------------------------------------- reacting

    async def _react(self, result: UpdateResult) -> None:
        """Everything that places an order, after the database already agrees.

        Order matters here. Trailing runs before the bracket converges, because
        it writes the new stop price and the convergence is what turns that into
        an order -- doing it the other way round would place the ladder, then
        immediately replace the stop it had just placed.
        """
        trade_id = result.trade_id
        if trade_id is None:  # pragma: no cover - guarded by the caller
            return

        for index in result.filled_targets:
            await self._announce_target(trade_id, index)
            await self._trailing.on_target_filled(trade_id, index)

        if result.purpose is OrderPurpose.SL and result.filled_more:
            await self._announce_stop(trade_id)

        # Converge in every case, including a closed trade: that is what takes
        # the remaining protective orders off a position that no longer exists.
        await self._brackets.sync(trade_id)

        if result.status is TradeStatus.CLOSED:
            await self._announce_close(trade_id)

    async def _announce_target(self, trade_id: int, tp_index: int) -> None:
        async with self._uow() as uow:
            trade = await uow.trades.get(trade_id)
            if trade is None:  # pragma: no cover
                return
            await uow.outbox.enqueue(
                kind=NotificationKind.TP_HIT,
                payload={
                    "trade_id": trade_id,
                    "symbol": trade.symbol,
                    "side": trade.side.value,
                    "tp_index": tp_index,
                    "closed_qty": str(trade.closed_qty),
                    "remaining_qty": str(trade.remaining_qty),
                },
                dedupe_key=f"tp_hit:{trade_id}:{tp_index}",
                correlation_id=trade.correlation_id,
            )

    async def _announce_stop(self, trade_id: int) -> None:
        """The stop fired. Its own event, not a variety of "closed".

        A target hitting is news in the middle of a trade; a stop hitting is the
        trade ending badly, and the two want different words. Keeping them
        separate also means the notification layer renders one template per
        event rather than one template that inspects an exit reason -- and it is
        the exit reason that distinguishes a stop from a stop that had trailed
        to profit, which are opposite outcomes wearing the same order type.
        """
        async with self._uow() as uow:
            trade = await uow.trades.get(trade_id)
            if trade is None:  # pragma: no cover
                return
            await uow.outbox.enqueue(
                kind=NotificationKind.SL_HIT,
                payload={
                    "trade_id": trade_id,
                    "symbol": trade.symbol,
                    "side": trade.side.value,
                    "stop_price": str(trade.sl_price),
                    "initial_stop_price": str(trade.initial_sl_price),
                    "trailed": trade.sl_price != trade.initial_sl_price,
                    "closed_qty": str(trade.closed_qty),
                    "remaining_qty": str(trade.remaining_qty),
                },
                dedupe_key=f"sl_hit:{trade_id}",
                correlation_id=trade.correlation_id,
            )

    async def _announce_close(self, trade_id: int) -> None:
        """One message per closed trade, and it says why.

        The daily counters move here rather than at decision time, because a
        stop-loss count is a count of *losses taken*, and until the position
        closes there is nothing to count.
        """
        async with self._uow() as uow:
            trade = await uow.trades.get(trade_id)
            if trade is None or trade.status is not TradeStatus.CLOSED:  # pragma: no cover
                return
            balances = await uow.accounts.latest_balances()
            balance = balances.get(int(trade.exchange_account_id))

            await uow.outbox.enqueue(
                kind=NotificationKind.POSITION_CLOSED,
                payload={
                    "trade_id": trade_id,
                    "symbol": trade.symbol,
                    "side": trade.side.value,
                    "qty": str(trade.filled_qty),
                    "avg_entry": str(trade.avg_entry_price),
                    "realized_pnl": str(trade.realized_pnl),
                    "fees": str(trade.fees_paid),
                    "currency": balance.asset if balance is not None else "USDT",
                    "exit_reason": trade.exit_reason.value if trade.exit_reason else None,
                },
                dedupe_key=f"closed:{trade_id}",
                correlation_id=trade.correlation_id,
            )


def net_pnl(realized: Decimal, fees: Decimal) -> Decimal:
    """What the account actually kept. Fees are not a rounding error.

    A perpetual charges on the way in and on the way out, and an equity curve
    that ignores them is optimistic by roughly one taker fee per trade -- which
    on a strategy taking several a day is the difference between a small edge
    and none.
    """
    return realized - fees


__all__ = ["OrderUpdates", "UpdateResult", "net_pnl"]
