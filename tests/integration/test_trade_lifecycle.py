"""A trade from the signal to the close, driven by real fills.

The executor and the bracket manager are tested separately; this is the arc they
only have together. A position opens, the market reaches the first target, the
rung fills, the stop moves to the price the position actually filled at, the
bracket replaces the stop order the venue is holding, and eventually the whole
thing closes and its protection comes off.

The price is moved by hand and the paper adapter is polled, so every fill here
is a real fill through the same code path a live venue takes -- matched against
the venue's own tick and step rules, and reported back through the same
snapshots the WebSocket would deliver.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest
from sqlalchemy import select

from src.config.timezones import DEFAULT_TIMEZONE, local_date
from src.db.models.ops import NotificationOutbox
from src.domain.enums import (
    AuditActor,
    ExitReason,
    LegKind,
    LegStatus,
    NotificationKind,
    OrderPurpose,
    OrderSide,
    OrderStatus,
    OrderType,
    Side,
    TradeStatus,
)
from src.exchanges.capabilities import PAPER
from src.exchanges.errors import ExchangeError
from src.exchanges.models import PositionSnapshot
from src.trading.bracket import BracketManager
from src.trading.closer import Closer
from src.trading.executor import Executor
from src.trading.trailing import TrailingEngine
from src.trading.updates import OrderUpdates
from tests.support.world import SYMBOL, World

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def drive(
    market,
    adapter,
    updates: OrderUpdates,
    uow_factory,
    account_id: int,
    price: str,
) -> None:
    """Move the market, let the simulator match, and deliver what it matched.

    The delivery is the reconciler's mechanism rather than the stream's -- ask
    the venue about each order we have not settled, by our own client order id
    -- because that is the path that has to work when the socket has been down,
    and it goes through exactly the same idempotent apply the stream uses.
    """
    market.prices[SYMBOL] = Decimal(price)
    await adapter.poll(SYMBOL)

    async with uow_factory.read_only() as uow:
        outstanding = [
            (order.symbol, order.client_order_id)
            for order in await uow.orders.unsettled(exchange_account_id=account_id)
        ]
    for symbol, client_order_id in outstanding:
        snapshot = await adapter.fetch_order(symbol, client_order_id=client_order_id)
        await updates.on_order(account_id, snapshot)


async def queued_kinds(uow_factory) -> list[NotificationKind]:
    """Every notification waiting in the outbox, in the order it was written."""
    async with uow_factory.read_only() as uow:
        return [row.kind for row in await uow.outbox.list_all()]


class TestArc:
    async def test_a_target_fills_and_the_stop_moves_to_the_real_entry(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        updates: OrderUpdates,
        adapter,
        market,
        uow_factory,
    ) -> None:
        """The client-approved MT behaviour: TP1 hit, stop to entry.

        Break-even means the price it *filled* at, not the entry the channel
        wrote. On a market entry into a fast move those are different numbers,
        and a stop at the second one is a small win or a small loss chosen at
        random.
        """
        opened = (await executor.open_trade((await world.signal()).id, world.route))[0]
        trade_id = opened.trade_id or 0
        await brackets.sync(trade_id)

        async with uow_factory.read_only() as uow:
            before = await uow.trades.get(trade_id)
            assert before is not None
            entry_price = before.avg_entry_price
            assert before.sl_price == Decimal(70_000)
            assert entry_price is not None

        await drive(market, adapter, updates, uow_factory, world.account.id, "74000")

        async with uow_factory.read_only() as uow:
            after = await uow.trades.get(trade_id)
            assert after is not None
            status, stop, initial, remaining = (
                after.status,
                after.sl_price,
                after.initial_sl_price,
                after.remaining_qty,
            )
            tp1_status = next(
                leg.status
                for leg in await uow.trades.legs(trade_id)
                if leg.kind is LegKind.TP and leg.leg_index == 1
            )
            live_stops = [
                (order.trigger_price, order.amount)
                for order in await uow.orders.for_trade(trade_id)
                if order.purpose is OrderPurpose.SL
                and order.status in (OrderStatus.SUBMITTED, OrderStatus.OPEN)
            ]

        assert tp1_status is LegStatus.FILLED
        assert status is TradeStatus.SCALING_OUT
        # The stop moved to the fill, and `initial_sl_price` did not: every
        # R-multiple in every report is measured against the original.
        assert stop == entry_price
        assert initial == Decimal(70_000)

        assert len(live_stops) == 1
        # Sized to what is left, not to what was planned. The Binance reference
        # replaces its stop at the pre-target volume and the venue refuses it --
        # after the old stop is already gone.
        assert live_stops[0] == (entry_price, remaining)

    async def test_the_stop_the_trail_replaced_is_cancelled_afterwards(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        updates: OrderUpdates,
        adapter,
        market,
        uow_factory,
    ) -> None:
        """Replacement first, cancellation second, and never the other way.

        For the moment both are live the position is over-protected, which is
        harmless -- both are reduce-only. Cancelling first leaves it unprotected
        if the replacement then fails, which is the reference's trailing bug.
        """
        opened = (await executor.open_trade((await world.signal()).id, world.route))[0]
        trade_id = opened.trade_id or 0
        await brackets.sync(trade_id)
        await drive(market, adapter, updates, uow_factory, world.account.id, "74000")

        async with uow_factory.read_only() as uow:
            stops = [
                order.status.value
                for order in await uow.orders.for_trade(trade_id)
                if order.purpose is OrderPurpose.SL
            ]
        assert len(stops) == 2, "one original, one replacement"
        assert sorted(stops) == ["cancelled", "open"]

    async def test_trailing_twice_on_the_same_rung_changes_nothing(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        updates: OrderUpdates,
        trailing: TrailingEngine,
        adapter,
        market,
        uow_factory,
    ) -> None:
        """Redelivery is normal. MT needs a persisted set of processed deal
        tickets for this; here the stop already in place *is* the record, and
        the interpreter refuses any proposal that does not improve on it."""
        opened = (await executor.open_trade((await world.signal()).id, world.route))[0]
        trade_id = opened.trade_id or 0
        await brackets.sync(trade_id)
        await drive(market, adapter, updates, uow_factory, world.account.id, "74000")

        async with uow_factory.read_only() as uow:
            before = await uow.trades.get(trade_id)
            assert before is not None
            stop_before = before.sl_price
            orders_before = len(list(await uow.orders.for_trade(trade_id)))
            assert stop_before is not None

        again = await trailing.on_target_filled(trade_id, 1)
        assert not again.moved

        async with uow_factory.read_only() as uow:
            after = await uow.trades.get(trade_id)
            assert after is not None
            assert after.sl_price == stop_before
            assert len(list(await uow.orders.for_trade(trade_id))) == orders_before

    async def test_a_target_manager_close_announces_its_rung_and_trails(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        updates: OrderUpdates,
        pool,
        market,
        uow_factory,
    ) -> None:
        """The one-TP venue closes TP1 with a market order of ours.

        That close used to mark the leg filled and stop there: no "target hit"
        message, and the TP1 trailing rule never ran. Only the broker's last
        target announced itself, which is why a ladder could report TP3 alone
        (trade 57, 2026-12-09).
        """
        opened = (await executor.open_trade((await world.signal()).id, world.route))[0]
        trade_id = opened.trade_id or 0
        await brackets.sync(trade_id)
        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            entry = trade.avg_entry_price
            assert entry is not None
            tp1 = next(
                leg
                for leg in await uow.trades.legs(trade_id)
                if leg.kind is LegKind.TP and leg.leg_index == 1
            )
            tp1_id, tp1_qty = int(tp1.id), tp1.planned_qty

        # The rung is crossed; the paper ladder must not fire first, so the
        # close is the target manager's, not a resting TP order's fill.
        market.prices[SYMBOL] = Decimal("74000")
        result = await Closer(uow_factory, pool, brackets, updates=updates).close(
            trade_id,
            quantity=tp1_qty,
            reason=ExitReason.TP,
            actor=AuditActor.SYSTEM,
            target_leg_id=tp1_id,
        )
        assert result.accepted

        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            sl_price = trade.sl_price
            keys = set(
                (
                    await uow.session.execute(
                        select(NotificationOutbox.dedupe_key).where(
                            NotificationOutbox.dedupe_key.in_(
                                [f"tp_hit:{trade_id}:1", f"trail:{trade_id}:1"]
                            )
                        )
                    )
                )
                .scalars()
                .all()
            )

        assert sl_price == entry, "TP1 moves the stop to the price the position filled at"
        assert keys == {f"tp_hit:{trade_id}:1", f"trail:{trade_id}:1"}

    async def test_the_last_target_on_a_flat_trade_does_not_move_the_stop(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        trailing: TrailingEngine,
        pool,
        uow_factory,
    ) -> None:
        """Trade 57 moved its stop to TP2 after TP3 closed the whole position.

        The rule was configured, but there is no position left for it to
        protect; the message was about a trade that had already ended.
        """
        world.profile.trailing_rules = [
            {"on": "tp", "index": 3, "action": "sl_to_tp", "tp_index": 2, "offset_pct": "0"}
        ]
        await world.session.flush()
        opened = (await executor.open_trade((await world.signal()).id, world.route))[0]
        trade_id = opened.trade_id or 0
        await brackets.sync(trade_id)
        result = await Closer(uow_factory, pool, brackets).close(trade_id, percent=Decimal(100))
        assert result.accepted

        outcome = await trailing.on_target_filled(trade_id, 3)
        assert not outcome.moved
        assert any("flat" in note for note in outcome.notes)

    async def test_the_position_closes_and_its_protection_comes_off(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        updates: OrderUpdates,
        adapter,
        market,
        uow_factory,
    ) -> None:
        opened = (await executor.open_trade((await world.signal()).id, world.route))[0]
        trade_id = opened.trade_id or 0
        await brackets.sync(trade_id)

        for price in ("74000", "76000", "78000"):
            await drive(market, adapter, updates, uow_factory, world.account.id, price)

        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            status, reason, remaining, closed_at = (
                trade.status,
                trade.exit_reason,
                trade.remaining_qty,
                trade.closed_at,
            )
        assert status is TradeStatus.CLOSED
        assert reason is ExitReason.TP
        assert remaining == Decimal(0)
        assert closed_at is not None

        # Nothing of ours is left resting on the venue for a position that no
        # longer exists -- including the stop that rode in on the entry order
        # and never had a row of its own.
        assert not await adapter.fetch_open_orders(SYMBOL)
        assert not await adapter.fetch_positions()

    async def test_a_stop_that_had_trailed_reports_as_a_trailed_exit(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        updates: OrderUpdates,
        adapter,
        market,
        uow_factory,
    ) -> None:
        """The order looks identical either way. Reporting a break-even exit as
        a full loss is how an equity curve stops matching the account."""
        opened = (await executor.open_trade((await world.signal()).id, world.route))[0]
        trade_id = opened.trade_id or 0
        await brackets.sync(trade_id)

        await drive(market, adapter, updates, uow_factory, world.account.id, "74000")
        await drive(market, adapter, updates, uow_factory, world.account.id, "71000")

        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            status, reason = trade.status, trade.exit_reason
        assert status is TradeStatus.CLOSED
        assert reason is ExitReason.TRAILING_SL


class TestOneTpProtection:
    """A venue with one attached TP still has a stop that must move.

    The bracket used to return "protected" for such a venue without touching
    the position; trailing changed only the trade row. Trade 62, 2026-12-09:
    the row said 1.08661 and the broker still held 1.08770.
    """

    async def test_a_trailed_stop_is_sent_to_a_one_tp_venue(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        adapter,
        uow_factory,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        opened = (await executor.open_trade((await world.signal()).id, world.route))[0]
        trade_id = opened.trade_id or 0
        await brackets.sync(trade_id)
        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            entry = trade.avg_entry_price
            assert entry is not None
            last_tp = max(
                (leg for leg in await uow.trades.legs(trade_id) if leg.kind is LegKind.TP),
                key=lambda leg: leg.leg_index,
            )
            last_tp_price = last_tp.target_price
        assert last_tp_price is not None

        # The venue reports the original stop and the attached target.
        state = {"sl": Decimal("70000"), "tp": last_tp_price}
        calls: list[tuple[str, Side, Decimal | None, Decimal | None]] = []

        async def positions(symbols=None, fresh=False):
            return (
                PositionSnapshot(
                    symbol=SYMBOL,
                    side=Side.LONG,
                    contracts=Decimal("0.0451"),
                    entry_price=Decimal("72000"),
                    ticket="P-62",
                    stop_loss=state["sl"],
                    take_profit=state["tp"],
                ),
            )

        async def amend(symbol, side, *, stop_loss, take_profit):
            calls.append((symbol, side, stop_loss, take_profit))
            state["sl"], state["tp"] = stop_loss, take_profit

        monkeypatch.setattr(adapter, "fetch_positions", positions)
        monkeypatch.setattr(adapter, "amend_protection", amend)
        monkeypatch.setattr(adapter, "capabilities", replace(PAPER, multi_target_positions=False))
        async with uow_factory() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            trade.exchange_position_id = "P-62"
            trade.sl_price = entry

        first = await brackets.sync(trade_id)
        assert calls == [(SYMBOL, Side.LONG, entry, last_tp_price)]
        assert first.replaced

        second = await brackets.sync(trade_id)
        assert calls == [(SYMBOL, Side.LONG, entry, last_tp_price)], "idempotent"
        assert second.already_correct


class TestTheMarketDoesNotWait:
    """A rung the market crossed before the bracket could rest it.

    Trade #568, 2026-10-17: an ETC short whose entry had been open for days,
    and whose bracket was only placed once the reconciler got to it -- by then
    the price sat below rung one. BingX refuses a take-profit trigger that is
    not lower than the current price for a short (110414), and a refusal is
    absolute: there is no moment when that trigger could ever rest. The old
    convergence planned purely from rows, so it re-placed the doomed rung
    every sweep and told the owner about each failure -- some three hundred
    and fifty identical alerts. The convergence now reads the mark price
    before sending anything and books a crossed rung at the market, which for
    a crossed level is at least as good as the target it aimed for.
    """

    async def test_a_rung_the_market_crossed_is_taken_at_the_market(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        adapter,
        market,
        uow_factory,
    ) -> None:
        opened = (
            await executor.open_trade(
                (await world.signal(side=Side.SHORT, stop="74000", tps=["69000", "66000"])).id,
                world.route,
            )
        )[0]
        trade_id = opened.trade_id or 0

        # No bracket was placed yet, and the price is already between rung one
        # and rung two -- trade 568's shape exactly.
        market.prices[SYMBOL] = Decimal("68000")

        report = await brackets.sync(trade_id)

        assert report.failed == []
        assert report.taken == ["tp1@69000"]
        assert set(report.placed) == {"sl1@74000", "tp2@66000"}

        async with uow_factory.read_only() as uow:
            leg_facts = {
                (leg.kind, leg.leg_index): (leg.id, leg.planned_qty, leg.status)
                for leg in await uow.trades.legs(trade_id)
            }
            tp1_id, planned, leg_status = leg_facts[(LegKind.TP, 1)]
            # Every order row this trade carries for rung one: exactly one, and
            # it is the market close -- the refused trigger was never minted.
            tp1_rows = [
                (
                    row.order_type,
                    row.side,
                    row.reduce_only,
                    row.status,
                    row.filled,
                    row.client_order_id,
                )
                for row in await uow.orders.for_trade(trade_id)
                if row.purpose is OrderPurpose.TP and row.position_leg_id == tp1_id
            ]
            trade_row = await uow.trades.get(trade_id)
            closed_qty, remaining = trade_row.closed_qty, trade_row.remaining_qty

        # What survives the session is plain values. The crossed rung went out
        # as its own reduce-only market close, attached to its leg -- never as
        # the trigger the venue would refuse.
        assert len(tp1_rows) == 1
        (order_type, side, reduce_only, status, filled, client_id) = tp1_rows[0]
        assert order_type is OrderType.MARKET
        assert reduce_only is True
        assert side is OrderSide.BUY  # the close of a short
        assert status is OrderStatus.FILLED
        assert filled == planned

        # The books say what the fill said: the target took its share.
        assert leg_status is LegStatus.FILLED
        assert closed_qty == planned
        assert remaining == leg_facts[(LegKind.TP, 2)][1]

        # Rung two and the stop rest at the venue; rung one's doomed trigger
        # was never sent.
        resting_ids = {order.client_order_id for order in await adapter.fetch_open_orders(SYMBOL)}
        assert client_id not in resting_ids
        rests = await adapter.fetch_open_orders(SYMBOL)
        assert any(order.trigger_price == Decimal("66000") for order in rests)

        # The next sweep re-derives the ladder for the remaining quantity --
        # and re-sizes the stop to it, replacing the one sized for the old one.
        second = await brackets.sync(trade_id)
        assert second.taken == []
        assert second.failed == []
        assert set(second.already_correct) == {"tp2@66000"}
        assert set(second.replaced) == {"sl1@74000"}

        async with uow_factory.read_only() as uow:
            sl_rows = [
                (row.status, row.amount)
                for row in await uow.orders.for_trade(trade_id)
                if row.purpose is OrderPurpose.SL
            ]
        assert any(status.is_live and amount == remaining for status, amount in sl_rows)
        assert all(
            status is OrderStatus.CANCELLED for status, amount in sl_rows if amount != remaining
        )

        kinds = await queued_kinds(uow_factory)
        assert NotificationKind.ORDER_FAILED not in kinds
        assert NotificationKind.PROTECTION_FAILED not in kinds

    async def test_a_trade_whose_only_rung_is_behind_the_market_closes_clean(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        updates: OrderUpdates,
        adapter,
        market,
        uow_factory,
    ) -> None:
        """Everything the plan still owed was behind the mark: the trade is over.

        The take empties the position, so there is nothing left for the stop to
        protect, no stop goes out, and the exit books as a target -- the same
        exit a resting trigger would have produced.
        """
        opened = (
            await executor.open_trade(
                (await world.signal(side=Side.SHORT, stop="74000", tps=["69000"])).id,
                world.route,
            )
        )[0]
        trade_id = opened.trade_id or 0
        market.prices[SYMBOL] = Decimal("68000")

        report = await brackets.sync(trade_id)
        assert report.taken == ["tp1@69000"]

        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            status, reason = (trade.status, trade.exit_reason) if trade else (None, None)
        assert status is TradeStatus.CLOSED
        assert reason is ExitReason.TP

        # The next sweep runs the flat branch and takes the ridden-on stop off,
        # instead of trying to place a stop for a position that does not exist.
        await drive(market, adapter, updates, uow_factory, world.account.id, "68000")
        second = await brackets.sync(trade_id)
        assert "nothing to protect: the position is flat" in second.notes
        assert second.placed == [] and second.replaced == [] and second.taken == []
        assert not await adapter.fetch_open_orders(SYMBOL)

    async def test_a_persistent_refusal_alerts_the_owner_once(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        adapter,
        market,
        uow_factory,
    ) -> None:
        """The storm trade 568's owner sat through must not happen again.

        Whatever refuses a leg -- the venue's trigger rule, an outage --
        refuses it on every sweep. The order rows keep the audit of every
        attempt; the owner's Telegram gets the story once per *combination*
        of failed legs, not once per sweep.
        """
        opened = (
            await executor.open_trade(
                (await world.signal(side=Side.SHORT, stop="74000", tps=["69000", "66000"])).id,
                world.route,
            )
        )[0]
        trade_id = opened.trade_id or 0
        market.prices[SYMBOL] = Decimal("68000")  # rung one crossed: the take path runs

        async def refusing(symbol, side, *, client_order_id, amount):
            raise ExchangeError("venue unreachable", venue="paper")

        adapter.close_position = refusing

        for _ in range(3):
            report = await brackets.sync(trade_id)
            assert report.taken == []

        async with uow_factory.read_only() as uow:
            takes = [
                row.status
                for row in await uow.orders.for_trade(trade_id)
                if row.purpose is OrderPurpose.TP and row.order_type is OrderType.MARKET
            ]
            alerts = [
                (row.dedupe_key, row.payload)
                for row in await uow.outbox.list_all()
                if row.kind is NotificationKind.ORDER_FAILED
            ]

        # The audits are per attempt; the telegram is not.
        assert len(takes) == 3
        assert all(status is OrderStatus.REJECTED for status in takes)

        assert len(alerts) == 1
        (key, payload) = alerts[0]
        assert key is not None and key.startswith("order_failed:")
        assert payload["protected"] is True  # the stop went out and stayed
        assert payload["failed"] == ["tp1@69000: venue unreachable | venue=paper"]


class TestWhatTheOwnerIsTold:
    """The events phase 6 will render. Emitted here, sent there.

    Checked as a set rather than one at a time, because the thing that goes
    wrong is an event nobody emits -- a template written for a kind that never
    arrives, or a real outcome the owner is never told about.
    """

    async def test_a_target_and_a_close_are_separate_events(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        updates: OrderUpdates,
        adapter,
        market,
        uow_factory,
    ) -> None:
        opened = (await executor.open_trade((await world.signal()).id, world.route))[0]
        await brackets.sync(opened.trade_id or 0)
        for price in ("74000", "76000", "78000"):
            await drive(market, adapter, updates, uow_factory, world.account.id, price)

        kinds = await queued_kinds(uow_factory)
        assert NotificationKind.ORDERS_REGISTERED in kinds
        assert NotificationKind.TP_HIT in kinds
        assert NotificationKind.TRAILING_MOVED in kinds
        assert NotificationKind.POSITION_CLOSED in kinds
        assert NotificationKind.SL_HIT not in kinds

    async def test_a_stop_that_is_replaced_is_not_a_stop_that_fired(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        updates: OrderUpdates,
        adapter,
        market,
        uow_factory,
        pool,
        locks,
    ) -> None:
        """Moving the stop cancels the old stop order. That is not a stop hit.

        On the client's demo account a 25% close resized the stop, the old stop
        order came back cancelled, and the owner was sent "🔴 stop-loss hit" for
        a position that was still open -- under a dedupe key that would have
        swallowed the real one later.
        """
        from src.trading.closer import Closer

        closer = Closer(uow_factory, pool, brackets, locks=locks)
        opened = (await executor.open_trade((await world.signal()).id, world.route))[0]
        trade_id = opened.trade_id or 0
        await brackets.sync(trade_id)

        change = await closer.move_stop(trade_id, Decimal(71_500))
        assert change.applied, change.detail
        await drive(market, adapter, updates, uow_factory, world.account.id, "73000")

        kinds = await queued_kinds(uow_factory)
        assert NotificationKind.SL_HIT not in kinds

    async def test_the_position_actually_existing_is_its_own_event(
        self,
        world: World,
        executor: Executor,
        uow_factory,
    ) -> None:
        """ "Orders registered" is intent. "Position opened" is the fact.

        On a market entry they land within a second of each other; on a limit
        entry they can be an hour apart, and only the second one means money is
        at risk. One message that tried to be both would have to be written
        before the fill price is known.
        """
        await executor.open_trade((await world.signal()).id, world.route)

        kinds = await queued_kinds(uow_factory)
        assert NotificationKind.ORDERS_REGISTERED in kinds
        assert NotificationKind.POSITION_OPENED in kinds

    async def test_the_owner_is_told_once_however_often_the_trade_is_recomputed(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        updates: OrderUpdates,
        adapter,
        market,
        uow_factory,
    ) -> None:
        """Every fill, every stream event and every reconciler sweep recomputes
        the trade, and each one passes the point where this is enqueued."""
        opened = (await executor.open_trade((await world.signal()).id, world.route))[0]
        await brackets.sync(opened.trade_id or 0)
        for _ in range(3):
            await drive(market, adapter, updates, uow_factory, world.account.id, "74000")

        kinds = await queued_kinds(uow_factory)
        assert kinds.count(NotificationKind.POSITION_OPENED) == 1

    async def test_a_stop_firing_is_its_own_event(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        updates: OrderUpdates,
        adapter,
        market,
        uow_factory,
    ) -> None:
        """A target hitting is news mid-trade; a stop hitting is the trade
        ending badly. Rendering both from one "closed" template would lose the
        distinction that matters most to whoever is reading it."""
        opened = (await executor.open_trade((await world.signal()).id, world.route))[0]
        await brackets.sync(opened.trade_id or 0)
        await drive(market, adapter, updates, uow_factory, world.account.id, "69000")

        kinds = await queued_kinds(uow_factory)
        assert NotificationKind.SL_HIT in kinds
        assert NotificationKind.POSITION_CLOSED in kinds
        assert NotificationKind.TP_HIT not in kinds

    async def test_each_event_is_queued_once_however_often_it_is_delivered(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        updates: OrderUpdates,
        adapter,
        market,
        uow_factory,
    ) -> None:
        """Venue events arrive more than once. The owner's phone should not."""
        opened = (await executor.open_trade((await world.signal()).id, world.route))[0]
        await brackets.sync(opened.trade_id or 0)
        for _ in range(3):
            await drive(market, adapter, updates, uow_factory, world.account.id, "74000")

        kinds = await queued_kinds(uow_factory)
        assert kinds.count(NotificationKind.TP_HIT) == 1
        assert kinds.count(NotificationKind.TRAILING_MOVED) == 1


async def closing_day(uow_factory, trade_id: int):
    """The trade, and the counters of the owner's day it closed on."""
    async with uow_factory.read_only() as uow:
        trade = await uow.trades.get(trade_id)
        assert trade is not None and trade.closed_at is not None
        day = local_date(trade.closed_at, DEFAULT_TIMEZONE)
        stat = await uow.daily_stats.for_date(
            exchange_account_id=trade.exchange_account_id, stat_date=day
        )
        assert stat is not None, "a close must reach the day's row"
        return (
            (trade.realized_pnl, trade.fees_paid),
            (stat.sl_count, stat.tp_count, stat.realized_pnl_usd, stat.fees_usd),
        )


class TestTheDaysCounters:
    """Found on the client's demo account, 2026-09-13: a stop and a target both
    closed that day and `daily_stat` read 0 stops, 0 targets, 0.00. Nothing
    called `record_close`, so the daily stop-loss limit could never engage and
    `/status`, the dashboard and the nightly summary all reported an empty day."""

    async def test_a_stop_counts_against_the_day(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        updates: OrderUpdates,
        adapter,
        market,
        uow_factory,
    ) -> None:
        opened = (await executor.open_trade((await world.signal()).id, world.route))[0]
        trade_id = opened.trade_id or 0
        await brackets.sync(trade_id)
        await drive(market, adapter, updates, uow_factory, world.account.id, "69000")

        (pnl, fees), (stops, targets, day_pnl, day_fees) = await closing_day(uow_factory, trade_id)
        assert (stops, targets) == (1, 0)
        assert pnl < 0
        assert (day_pnl, day_fees) == (pnl, fees)

    async def test_a_target_exit_counts_as_a_target_and_a_replay_counts_nothing(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        updates: OrderUpdates,
        adapter,
        market,
        uow_factory,
    ) -> None:
        opened = (await executor.open_trade((await world.signal()).id, world.route))[0]
        trade_id = opened.trade_id or 0
        await brackets.sync(trade_id)
        for price in ("74000", "76000", "78000"):
            await drive(market, adapter, updates, uow_factory, world.account.id, price)
        first = await closing_day(uow_factory, trade_id)

        # The same venue state delivered again, as the stream and the reconciler
        # both do: the day must not count the close twice.
        for price in ("78000", "78000"):
            await drive(market, adapter, updates, uow_factory, world.account.id, price)
        again = await closing_day(uow_factory, trade_id)

        (pnl, _fees), (stops, targets, day_pnl, _day_fees) = first
        assert (stops, targets) == (0, 1)
        assert pnl > 0
        assert day_pnl == pnl
        assert again == first
