"""Closing a position, moving its stop, and abandoning an entry that never filled.

Everything here is **owner-initiated**, and that is a decision rather than an
accident of scope.

    The client's instruction, 2026-08-24: channel-side management messages --
    "move to risk-free", "close half", "stop to entry" -- are **not** to be
    acted on. Not now and not in a later phase, until they say otherwise. The
    criterion is signals; risk management belongs to the owner and to this bot,
    not to the channel.

So nothing in this module has a caller in the ingestion path. The parser still
recognises those messages and records what they said -- that costs nothing and
means the decision can be revisited from real data -- but a ``close`` or an
``update_sl`` signal never reaches an order. The executor refuses it by name at
the top of its pipeline, and this module is reached only from the Mini App, the
bot, and the watchdog.

Three operations, and each has one property worth stating.

**A close is recorded before it is sent**, like every other order in this
system, so a timeout leaves a row the reconciler can settle rather than a market
order nobody can account for.

**A partial close resizes the protection afterwards.** The remaining stop must
cover what is left and no more; a reduce-only stop sized for the old position is
harmless on most venues and rejected on some, and neither is a state worth
being in.

**An expiry is silent.** An entry that never filled is not news -- MT makes the
same choice explicitly, and it is right: loud on a fill, quiet on a non-event.
What is not silent is an expiry that *fails* to cancel, because that leaves a
live order for a trade the system has stopped watching.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from src.config.logging import get_logger
from src.db.base import utcnow
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import (
    AuditActor,
    ExitReason,
    NotificationKind,
    OrderPurpose,
    OrderStatus,
    OrderType,
    Side,
    TradeStatus,
)
from src.domain.money import HUNDRED, ZERO, RoundDir, percent_of
from src.exchanges.errors import AmbiguousResultError, ExchangeError
from src.exchanges.models import SymbolSpec
from src.exchanges.port import EntryRequest, ExchangeAdapter, StopSpec
from src.runtime.adapters import AdapterPool
from src.runtime.lifecycle import Lifecycle
from src.runtime.locks import KeyedLocks, trade_key
from src.trading.bracket import BracketManager
from src.trading.entries import closing_order_side, opening_order_side
from src.trading.fills import refresh
from src.trading.orders import apply_ack, live, mark_status, new_order_row, verify_ack
from src.trading.trailing import TrailingEngine
from src.trading.updates import OrderUpdates, UpdateResult

log = get_logger(__name__)

#: Statuses in which an entry order may still be resting. A trade that is
#: closing, emergency-closing or already protection-failed is being dealt with
#: by something else, and cancelling its orders underneath that would be a
#: second opinion arriving at the worst possible moment.
_EXPIRABLE = frozenset(
    {
        TradeStatus.PENDING,
        TradeStatus.OPENING,
        TradeStatus.OPEN,
        TradeStatus.SCALING_OUT,
    }
)


@dataclass(frozen=True, slots=True)
class CloseResult:
    """What one close did."""

    trade_id: int
    requested_qty: Decimal = ZERO
    accepted: bool = False
    detail: str = ""
    client_order_id: str | None = None


@dataclass(frozen=True, slots=True)
class StopChange:
    """What one stop move did."""

    trade_id: int
    previous: Decimal | None = None
    new_stop: Decimal | None = None
    applied: bool = False
    detail: str = ""


class Closer:
    """Owner-initiated exits, stop edits, and the expiry sweep."""

    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        adapters: AdapterPool,
        brackets: BracketManager,
        *,
        trailing: TrailingEngine | None = None,
        updates: OrderUpdates | None = None,
        lifecycle: Lifecycle | None = None,
        locks: KeyedLocks | None = None,
    ) -> None:
        self._uow = uow_factory
        self._adapters = adapters
        self._brackets = brackets
        self._trailing = trailing
        self._updates = updates
        self._lifecycle = lifecycle or Lifecycle()
        # `is not None`, not `or`: KeyedLocks defines __len__, so an empty one is
        # falsy and `locks or KeyedLocks()` silently discarded the shared table
        # every caller passes -- see the note in runtime/locks.py.
        self._locks = locks if locks is not None else KeyedLocks()

    # ------------------------------------------------------------- closing

    async def close(
        self,
        trade_id: int,
        *,
        percent: Decimal | None = None,
        quantity: Decimal | None = None,
        reason: ExitReason = ExitReason.MANUAL,
        actor: AuditActor = AuditActor.OWNER,
        target_leg_id: int | None = None,
    ) -> CloseResult:
        """Close all of a position, a percentage of what is left, or an exact qty.

        ``percent`` is of the *remaining* quantity, not of the original. "Close
        half" said twice closes half and then half of the half, which is what
        the words mean and what a second tap on a phone should do.

        ``quantity`` is the target manager's route: an exact rung size, already
        expressed in venue units. ``target_leg_id`` links the close order to the
        take-profit leg so ``sync_legs`` marks that rung filled when the order
        fills, instead of leaving it pending behind a completed target.
        """
        async with self._uow.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            if trade is None:
                return CloseResult(trade_id=trade_id, detail="no such trade")
            if trade.remaining_qty <= ZERO:
                return CloseResult(trade_id=trade_id, detail="the position is already flat")
            account_id = int(trade.exchange_account_id)
            symbol, side, remaining = trade.symbol, trade.side, trade.remaining_qty

        adapter = self._adapters.find(account_id)
        if adapter is None:
            return CloseResult(trade_id=trade_id, detail="the account has no started adapter")

        spec = adapter.spec(symbol)
        reference_price = await adapter.mark_price(symbol)
        if quantity is not None:
            qty = min(spec.round_amount(quantity, RoundDir.DOWN), remaining)
        elif percent is None:
            qty = remaining
        else:
            qty = spec.round_amount(percent_of(remaining, min(percent, HUNDRED)), RoundDir.DOWN)
        if qty <= ZERO:
            return CloseResult(
                trade_id=trade_id,
                detail=f"{percent}% of {remaining} rounds to nothing at this venue's step size",
            )
        if qty < remaining and remaining - qty < min_remainder(spec, reference_price):
            # Closing this much would leave a remainder too small to ever trade
            # out of. Closing the lot is the only honest answer -- a position
            # stuck open below the venue minimum is a position nobody can exit.
            qty = remaining

        async with self._locks.hold(trade_key(account_id, symbol)):
            return await self._send_close(
                trade_id,
                adapter,
                account_id,
                symbol,
                side,
                qty,
                reason,
                actor,
                target_leg_id=target_leg_id,
            )

    async def _send_close(
        self,
        trade_id: int,
        adapter: ExchangeAdapter,
        account_id: int,
        symbol: str,
        side: Side,
        qty: Decimal,
        reason: ExitReason,
        actor: AuditActor,
        *,
        target_leg_id: int | None = None,
    ) -> CloseResult:
        async with self._uow() as uow:
            trade = await uow.trades.get(trade_id)
            if trade is None:  # pragma: no cover - read a moment ago
                return CloseResult(trade_id=trade_id, detail="no such trade")
            leg = (
                len(
                    [
                        o
                        for o in await uow.orders.for_trade(trade_id)
                        if o.purpose is OrderPurpose.CLOSE
                    ]
                )
                + 1
            )
            row = new_order_row(
                trade=trade,
                purpose=OrderPurpose.TP if target_leg_id is not None else OrderPurpose.CLOSE,
                leg=leg,
                order_type=OrderType.MARKET,
                side=closing_order_side(side),
                amount=qty,
                reduce_only=True,
                position_leg_id=target_leg_id,
                request={
                    "reason": reason.value,
                    "actor": actor.value,
                    **({"target_leg_id": target_leg_id} if target_leg_id else {}),
                },
            )
            uow.orders.add(row)
            if qty >= trade.remaining_qty:
                trade.status = TradeStatus.CLOSING
            await uow.audit.record(
                actor=actor,
                action="trade.close_requested",
                entity_type="trade",
                entity_id=trade_id,
                after={"qty": str(qty), "reason": reason.value},
                correlation_id=trade.correlation_id,
            )
            client_order_id = row.client_order_id

        try:
            ack = await self._lifecycle.shield(
                adapter.close_position(symbol, side, client_order_id=client_order_id, amount=qty),
                name="close_position",
                trade_id=trade_id,
            )
        except AmbiguousResultError as exc:
            async with self._uow() as uow:
                await mark_status(
                    uow,
                    exchange_account_id=account_id,
                    client_order_id=client_order_id,
                    status=OrderStatus.UNKNOWN,
                    error=str(exc),
                )
            log.error("closer.ambiguous", trade_id=trade_id, error=str(exc))
            return CloseResult(
                trade_id=trade_id,
                requested_qty=qty,
                client_order_id=client_order_id,
                detail="outcome unknown; left for the reconciler",
            )
        except ExchangeError as exc:
            async with self._uow() as uow:
                await mark_status(
                    uow,
                    exchange_account_id=account_id,
                    client_order_id=client_order_id,
                    status=OrderStatus.REJECTED,
                    error=str(exc),
                )
                trade = await uow.trades.get(trade_id)
                if trade is not None and trade.status is TradeStatus.CLOSING:
                    trade.status = TradeStatus.OPEN
            log.warning("closer.rejected", trade_id=trade_id, error=str(exc))
            return CloseResult(
                trade_id=trade_id,
                requested_qty=qty,
                client_order_id=client_order_id,
                detail=str(exc),
            )

        async with self._uow() as uow:
            order = await uow.orders.get_by_client_id(
                exchange_account_id=account_id, client_order_id=client_order_id
            )
            if order is not None:
                apply_ack(order, ack)
            trade = await uow.trades.get(trade_id)
            if trade is not None and trade.exit_reason is None and qty >= trade.filled_qty:
                trade.exit_reason = reason
            found = await refresh(uow, trade_id)

        # A close whose acknowledgement said nothing leaves the trade at
        # `closing` over a position that is already gone. Same rule, same read.
        await verify_ack(
            self._uow,
            adapter=adapter,
            account_id=account_id,
            trade_id=trade_id,
            ack=ack,
            symbol=symbol,
        )

        reacted = False
        if (
            target_leg_id is not None
            and found is not None
            and found.filled_targets
            and self._updates is not None
        ):
            # A target manager close marks its rung filled and used to stop
            # there: no "target hit" message, and the trailing rule for that
            # rung never ran. The venue's own target goes through this same
            # reaction, which is why only the last rung ever announced itself.
            await self._updates.react(
                UpdateResult(
                    trade_id=trade_id,
                    # A close that flattened the trade is announced by the
                    # deal report, with the venue's own P&L; this path only
                    # announces the rung and lets trailing see it.
                    status=found.status if found.status is not TradeStatus.CLOSED else None,
                    purpose=OrderPurpose.TP,
                    changed=True,
                    filled_more=True,
                    filled_targets=found.filled_targets,
                )
            )
            reacted = True

        # Whatever is left needs its protection resized; a flat position needs
        # its protection taken off. Both are the same convergence, and `react`
        # has already run it for a target.
        if not reacted:
            await self._brackets.sync(trade_id)
        log.info("closer.closed", trade_id=trade_id, qty=str(qty), reason=reason.value)
        return CloseResult(
            trade_id=trade_id, requested_qty=qty, accepted=True, client_order_id=client_order_id
        )

    # ---------------------------------------------------------- stop edits

    async def move_stop(
        self, trade_id: int, new_stop: Decimal, *, actor: AuditActor = AuditActor.OWNER
    ) -> StopChange:
        """Set the stop by hand, and let the bracket place it.

        Unlike a trailing rule, an owner **may** widen a stop. The invariant
        that a stop only moves toward profit governs rules the machine applies
        on its own; a person looking at a chart is allowed to decide otherwise,
        and refusing them would only mean they did it in the venue's app where
        this system cannot see it. It is audited either way.

        What is refused is a stop on the wrong side of the **market**, because
        that is not a stop -- it is an order to close at once, and it would fire
        the instant it was placed.

        **The market, not the entry.** This compared against the average entry
        with ``>=``, which made break-even -- a stop *at* the entry, the one move
        this button exists for -- impossible on every position, winning or not:
        "a long stop at 77305 is on the wrong side of 77305". What decides whether
        a stop fires on arrival is where the price is now. A long in profit may
        put its stop at the entry or above it; a long under water may not.
        """
        async with self._uow.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            if trade is None:
                return StopChange(trade_id=trade_id, detail="no such trade")
            if trade.remaining_qty <= ZERO:
                return StopChange(trade_id=trade_id, detail="the position is flat")
            side = trade.side
            previous = trade.sl_price
            account_id = int(trade.exchange_account_id)
            symbol = trade.symbol
            entry = trade.avg_entry_price

        if new_stop <= ZERO:
            return StopChange(trade_id=trade_id, previous=previous, detail="not a price")

        reference: Decimal | None = None
        adapter = self._adapters.find(account_id)
        if adapter is not None:
            try:
                reference = await adapter.mark_price(symbol)
            except ExchangeError as exc:
                log.warning("closer.stop_no_mark", trade_id=trade_id, error=str(exc))
        if reference is None and entry is not None:
            # No live price to judge by. Strictly beyond the entry is the most
            # that can be refused without one; the entry itself stays allowed,
            # because refusing break-even for want of a quote is the old bug.
            wrong_side = new_stop > entry if side is Side.LONG else new_stop < entry
            reference = entry if wrong_side else None
        if reference is not None:
            wrong_side = new_stop >= reference if side is Side.LONG else new_stop <= reference
            if wrong_side:
                return StopChange(
                    trade_id=trade_id,
                    previous=previous,
                    detail=(
                        f"a {side.value} stop at {new_stop} is on the wrong side of "
                        f"{reference} and would fire immediately"
                    ),
                )

        async with self._uow() as uow:
            trade = await uow.trades.get(trade_id)
            if trade is None:  # pragma: no cover
                return StopChange(trade_id=trade_id, detail="no such trade")
            trade.sl_price = new_stop
            await uow.audit.record(
                actor=actor,
                action="trade.stop_moved",
                entity_type="trade",
                entity_id=trade_id,
                before={"sl_price": str(previous)},
                after={"sl_price": str(new_stop)},
                correlation_id=trade.correlation_id,
            )

        report = await self._brackets.sync(trade_id)
        log.info(
            "closer.stop_moved",
            trade_id=trade_id,
            from_price=str(previous),
            to_price=str(new_stop),
            replaced=report.replaced,
        )
        return StopChange(trade_id=trade_id, previous=previous, new_stop=new_stop, applied=True)

    # -------------------------------------------------------------- expiry

    async def expire_stale(self, *, now: dt.datetime | None = None) -> list[int]:
        """Abandon entries that never filled, and say nothing about it.

        A crypto venue offers no good-till-date on a limit order, so unlike MT
        -- where the broker enforces the lifetime and the bot's only job is to
        notice afterwards -- this has to be swept for. What survives a restart
        is the ``expires_at`` column, not a timer, so a process that was down
        over the deadline still expires the order on its next sweep.

        The profile may ask for the opposite: ``limit_then_market`` means the
        owner wanted this trade more than they wanted the price, so at the
        deadline the resting limit becomes a market order rather than nothing.
        """
        now = now or utcnow()
        async with self._uow.read_only() as uow:
            candidates = [int(trade.id) for trade in await uow.trades.expiring(now=now)]

        expired: list[int] = []
        for trade_id in candidates:
            if await self._expire_one(trade_id):
                expired.append(trade_id)
        if expired:
            log.info("closer.expired", trades=expired)
        return expired

    async def cancel(self, trade_id: int, *, announce: bool = True) -> bool:
        """Abandon one entry by hand. The Mini App's cancel button.

        The same machinery the expiry sweep uses, deliberately: cancelling a
        resting entry has exactly one correct sequence -- pull the venue orders,
        check nothing filled while we were doing it, then settle the row -- and
        a second implementation of it would be a second chance to get the order
        of those wrong.

        What differs is only who asked. The sweep passes a deadline; this passes
        a person -- and the record says which. It used to write ``expired`` for
        both, with "expired before it filled" on the order, so an entry the
        owner cancelled a minute after it was placed read back as one the bot
        had let run out.

        ``announce=False`` is for a caller that tells the owner itself -- the
        bot's button replies in place, and a notification as well would say it
        twice. The Mini App's cancel said nothing at all, so the chat showed
        "orders registered" and then silence for an order that was gone.
        """
        return await self._expire_one(trade_id, by_owner=True, announce=announce)

    async def _expire_one(
        self, trade_id: int, *, by_owner: bool = False, announce: bool = True
    ) -> bool:
        async with self._uow.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            if trade is None or trade.status not in _EXPIRABLE:
                return False
            account_id = int(trade.exchange_account_id)
            symbol = trade.symbol
            side = trade.side
            resting = [
                (
                    order.client_order_id,
                    order.exchange_order_id,
                    order.amount,
                    bool((order.request_payload or {}).get("market_on_expiry")),
                )
                for order in live(list(await uow.orders.for_trade(trade_id)), OrderPurpose.ENTRY)
            ]
        if not resting:
            return False

        adapter = self._adapters.find(account_id)
        if adapter is None:
            log.warning("closer.expiry_no_adapter", trade_id=trade_id, account_id=account_id)
            return False

        async with self._locks.hold(trade_key(account_id, symbol)):
            chase = False
            for client_order_id, exchange_order_id, amount, market_on_expiry in resting:
                # Ask the venue first, and never cancel on the strength of our
                # own row. Running this against the BingX demo account produced
                # the failure it exists to prevent: a stop-entry had triggered
                # and filled while the row still said resting, the cancel was
                # tolerated as "already gone", and the trade was marked expired
                # over a live 0.35 BTC position. The reconciler adopted it, so
                # nothing was lost -- but an adopted position is one the
                # watchdog will not manage, with no ladder and no stop of ours.
                if await self._settled_meanwhile(
                    trade_id, account_id, adapter, symbol, client_order_id, exchange_order_id
                ):
                    log.info(
                        "closer.expiry_overtaken",
                        trade_id=trade_id,
                        client_order_id=client_order_id,
                        detail="the entry filled before the deadline was acted on",
                    )
                    return False

                try:
                    await adapter.cancel_order(
                        symbol,
                        client_order_id=client_order_id,
                        exchange_order_id=exchange_order_id,
                    )
                except ExchangeError as exc:
                    # Loud, unlike the expiry itself: a cancel that failed
                    # leaves a live order for a trade nothing is watching.
                    log.error(
                        "closer.expiry_cancel_failed",
                        trade_id=trade_id,
                        client_order_id=client_order_id,
                        error=str(exc),
                    )
                    return False
                async with self._uow() as uow:
                    await mark_status(
                        uow,
                        exchange_account_id=account_id,
                        client_order_id=client_order_id,
                        status=OrderStatus.CANCELLED,
                        error=(
                            "cancelled by the owner" if by_owner else "expired before it filled"
                        ),
                    )
                chase = chase or (market_on_expiry and amount > ZERO)

            if chase:
                return await self._chase(trade_id, adapter, account_id, symbol, side)

            async with self._uow() as uow:
                trade = await uow.trades.get(trade_id)
                if trade is None:  # pragma: no cover
                    return False
                await refresh(uow, trade_id)
                if trade.filled_qty <= ZERO:
                    trade.status = TradeStatus.CANCELLED if by_owner else TradeStatus.EXPIRED
                    trade.closed_at = utcnow()
                    trade.exit_reason = ExitReason.MANUAL if by_owner else ExitReason.EXPIRED
                    if by_owner:
                        await uow.audit.record(
                            actor=AuditActor.OWNER,
                            action="trade.entry_cancelled",
                            entity_type="trade",
                            entity_id=trade_id,
                            correlation_id=trade.correlation_id,
                        )
                    if announce:
                        await uow.outbox.enqueue(
                            kind=NotificationKind.ENTRY_WITHDRAWN,
                            payload={
                                "trade_id": trade_id,
                                "symbol": trade.symbol,
                                "side": trade.side.value,
                                "reason": "owner" if by_owner else "expired",
                            },
                            dedupe_key=f"withdrawn:{trade_id}",
                            correlation_id=trade.correlation_id,
                        )
        return True

    async def _settled_meanwhile(
        self,
        trade_id: int,
        account_id: int,
        adapter: ExchangeAdapter,
        symbol: str,
        client_order_id: str,
        exchange_order_id: str | None,
    ) -> bool:
        """Did this entry fill while we were deciding to abandon it?

        Returns ``True`` when the trade should be left alone -- and writes what
        the venue said before doing so, so the position is managed rather than
        merely spared.

        A cancel is not a question. Cancelling an order that has already filled
        succeeds on some venues and reports "order not exist" on others, and
        neither answer says the position exists. Asking first is the only way to
        tell the two apart, and it costs one read on the rare path where a
        deadline and a fill land together.
        """
        try:
            snapshot = await adapter.fetch_order(
                symbol,
                client_order_id=client_order_id,
                exchange_order_id=exchange_order_id,
            )
        except ExchangeError as exc:
            # Cannot tell. Doing nothing is the safe half: the deadline will
            # still be there on the next sweep, and the reconciler runs in
            # between.
            log.warning(
                "closer.expiry_unverified",
                trade_id=trade_id,
                client_order_id=client_order_id,
                error=str(exc),
            )
            return True

        if snapshot.filled <= ZERO and not snapshot.status.is_terminal:
            return False

        async with self._uow() as uow:
            order = await uow.orders.get_by_client_id(
                exchange_account_id=account_id, client_order_id=client_order_id
            )
            if order is not None:
                order.status = snapshot.status
                order.filled = snapshot.filled
                if snapshot.average is not None:
                    order.avg_fill_price = snapshot.average
            await refresh(uow, trade_id)

        if snapshot.filled > ZERO:
            # It is a position now, so it needs its protection rather than its
            # deadline.
            await self._brackets.sync(trade_id)
            return True

        # Terminal with nothing filled -- the venue already cancelled or
        # rejected it. Nothing to cancel, and the recomputation above has
        # already moved the trade off `pending`.
        return True

    async def _chase(
        self,
        trade_id: int,
        adapter: ExchangeAdapter,
        account_id: int,
        symbol: str,
        side: Side,
    ) -> bool:
        """``limit_then_market``: take the trade at the market instead of losing it."""
        async with self._uow() as uow:
            trade = await uow.trades.get(trade_id)
            if trade is None or trade.planned_qty is None:  # pragma: no cover
                return False
            amount = trade.planned_qty - trade.filled_qty
            if amount <= ZERO:  # pragma: no cover
                return False
            leg = len(list(await uow.orders.for_trade(trade_id))) + 1
            row = new_order_row(
                trade=trade,
                purpose=OrderPurpose.ENTRY,
                leg=leg,
                order_type=OrderType.MARKET,
                side=opening_order_side(side),
                amount=amount,
                request={"reason": "limit_then_market at expiry"},
            )
            uow.orders.add(row)
            client_order_id = row.client_order_id
            stop_price = trade.sl_price

        try:
            ack = await self._lifecycle.shield(
                adapter.place_entry(
                    EntryRequest(
                        symbol=symbol,
                        side=opening_order_side(side),
                        amount=amount,
                        client_order_id=client_order_id,
                        order_type=OrderType.MARKET,
                        stop_loss=StopSpec(trigger_price=stop_price) if stop_price else None,
                    )
                ),
                name="chase_entry",
                trade_id=trade_id,
            )
        except AmbiguousResultError as exc:
            # **A timeout is not a refusal, and this is a market order.**
            # `AmbiguousResultError` means the request may well have reached the
            # venue and filled; its own docstring says the caller marks the
            # order UNKNOWN and reconciles by `client_order_id`. Every other
            # placement in this system does. This one caught it under
            # `ExchangeError` below and wrote REJECTED -- and REJECTED is not in
            # `UNSETTLED_ORDER_STATUSES`, so the reconciler never looks at it
            # again. The result was a live position on the venue that nothing
            # here knew about: no ladder, no stop of ours, no watchdog.
            async with self._uow() as uow:
                await mark_status(
                    uow,
                    exchange_account_id=account_id,
                    client_order_id=client_order_id,
                    status=OrderStatus.UNKNOWN,
                    error=str(exc),
                )
            log.error("closer.chase_ambiguous", trade_id=trade_id, error=str(exc))
            # False, so the expiry reports nothing conclusive. The resting entry
            # is already cancelled, so the next sweep finds nothing to chase and
            # will not place a second market order on top of a possible fill.
            return False
        except ExchangeError as exc:
            async with self._uow() as uow:
                await mark_status(
                    uow,
                    exchange_account_id=account_id,
                    client_order_id=client_order_id,
                    status=OrderStatus.REJECTED,
                    error=str(exc),
                )
            log.warning("closer.chase_failed", trade_id=trade_id, error=str(exc))
            return False

        async with self._uow() as uow:
            order = await uow.orders.get_by_client_id(
                exchange_account_id=account_id, client_order_id=client_order_id
            )
            if order is not None:
                apply_ack(order, ack)
            trade = await uow.trades.get(trade_id)
            if trade is not None and ack.stop_attached:
                trade.sl_confirmed = True
            await refresh(uow, trade_id)

        await verify_ack(
            self._uow,
            adapter=adapter,
            account_id=account_id,
            trade_id=trade_id,
            ack=ack,
            symbol=symbol,
        )

        await self._brackets.sync(trade_id)
        log.info("closer.chased", trade_id=trade_id, qty=str(amount))
        return True

    # -------------------------------------------------------- notification

    async def announce(self, result: CloseResult, *, reason: ExitReason) -> None:
        """Tell the owner about part of a position they closed.

        **Nothing called this.** On the client's demo account, 2026-09-14, a 25%
        and then a 50% close from the Mini App sold three quarters of a BTC long
        and the chat said nothing. A close that leaves nothing is not announced
        here: its fill closes the trade, and that announcement already says how
        it ended and what it made.
        """
        if not result.accepted:
            return
        async with self._uow() as uow:
            trade = await uow.trades.get(result.trade_id)
            if trade is None:  # pragma: no cover
                return
            remaining = trade.remaining_qty
            order = (
                await uow.orders.get_by_client_id(
                    exchange_account_id=int(trade.exchange_account_id),
                    client_order_id=result.client_order_id,
                )
                if result.client_order_id
                else None
            )
            if order is None or order.filled < result.requested_qty:
                # The fill has not reached the trade yet, so what remains is
                # still counting the part just sold.
                remaining -= result.requested_qty - (order.filled if order else ZERO)
            if remaining <= ZERO:
                return
            await uow.outbox.enqueue(
                kind=NotificationKind.POSITION_CLOSED,
                payload={
                    "trade_id": result.trade_id,
                    "symbol": trade.symbol,
                    "side": trade.side.value,
                    "qty": str(result.requested_qty),
                    "remaining_qty": str(remaining),
                    "reason": reason.value,
                    "partial": True,
                },
                dedupe_key=f"manual_close:{result.client_order_id}",
                correlation_id=trade.correlation_id,
            )

    async def announce_stop(self, change: StopChange, *, break_even: bool = False) -> None:
        """Tell the owner their stop moved, when they moved it from the Mini App.

        The move itself landed on the venue and the chat heard nothing: on the
        client's demo account, 2026-09-14, a break-even from the positions sheet
        replaced the stop at BingX in silence, while a stop the trailing engine
        moves is always announced. Same kind as that one, marked as the owner's.
        """
        if not change.applied or change.new_stop is None:
            return
        async with self._uow() as uow:
            trade = await uow.trades.get(change.trade_id)
            if trade is None:  # pragma: no cover
                return
            await uow.outbox.enqueue(
                kind=NotificationKind.TRAILING_MOVED,
                payload={
                    "trade_id": change.trade_id,
                    "symbol": trade.symbol,
                    "side": trade.side.value,
                    "from": str(change.previous) if change.previous is not None else None,
                    "to": str(change.new_stop),
                    "manual": True,
                    "break_even": break_even,
                },
                correlation_id=trade.correlation_id,
            )


def min_remainder(spec: SymbolSpec, price: Decimal) -> Decimal:
    """The smallest position this venue will let anyone trade out of.

    A partial close that would leave less than this is promoted to a full one:
    a residue below the floor is a position nobody can exit, which is a worse
    outcome than closing slightly more than was asked for.
    """
    return spec.min_tradable_amount(price)


__all__ = ["CloseResult", "Closer", "StopChange", "min_remainder"]
