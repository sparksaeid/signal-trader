"""What the process finds when it comes back up.

Every test here simulates a specific way of dying and asks whether the sweep
puts the world back together. The rows are rewritten to exactly the state a
crash at that instant would have left -- an order sent but never recorded, a
position opened while the process was down, a stop that fired into silence --
and then the reconciler runs against a venue that really holds those orders.

This is the arm the reference projects do not have. The XT bot never compares
its table against the exchange at all, so a stop firing on the venue leaves a
row that says open for ever. The Binance bot re-attaches only the entry leg on
restart, so a position that filled during the outage is never protected again.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import replace
from decimal import Decimal

import pytest
from sqlalchemy import select

from src.db.base import utcnow
from src.db.models.ops import NotificationOutbox
from src.db.models.order import ExchangeOrder
from src.db.models.trade import Trade
from src.domain.enums import (
    EntryOrderType,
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
from src.exchanges.models import FillSnapshot, PositionSnapshot
from src.exchanges.port import EntryRequest, StopSpec, make_client_order_id
from src.trading.bracket import BracketManager
from src.trading.closer import Closer
from src.trading.executor import Executor
from src.trading.reconciler import Reconciler
from tests.support.world import SYMBOL, World

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def bare_trade(uow_factory, world: World, **overrides) -> int:
    """A trade row with no orders, for building a specific crash state on top of."""
    fields = {
        "exchange_account_id": world.account.id,
        "symbol": SYMBOL,
        "side": Side.LONG,
        "status": TradeStatus.PENDING,
        "planned_qty": Decimal("0.01"),
        "sl_price": Decimal(70_000),
        "initial_sl_price": Decimal(70_000),
    }
    fields.update(overrides)
    async with uow_factory() as uow:
        trade = uow.trades.add(Trade(**fields))
        await uow.flush()
        return int(trade.id)


async def intent_row(
    uow_factory,
    world: World,
    trade_id: int,
    *,
    status: OrderStatus,
    amount: str = "0.01",
) -> str:
    """An entry order row in a pre-answer state, as a crash would have left it."""
    async with uow_factory() as uow:
        client_order_id = make_client_order_id(
            trade_id=trade_id, purpose=OrderPurpose.ENTRY, leg=1, nonce="deadbeef"
        )
        uow.orders.add(
            ExchangeOrder(
                trade_id=trade_id,
                exchange_account_id=world.account.id,
                client_order_id=client_order_id,
                symbol=SYMBOL,
                purpose=OrderPurpose.ENTRY,
                order_type=OrderType.MARKET,
                side=OrderSide.BUY,
                amount=Decimal(amount),
                status=status,
            )
        )
        return client_order_id


class TestUncertainOrders:
    async def test_an_unknown_order_the_venue_never_saw_settles_as_never_placed(
        self,
        world: World,
        reconciler: Reconciler,
        uow_factory,
    ) -> None:
        """A timeout left the order unknown, and the venue has no record.

        Settling it is the whole payoff of committing the id first: without one
        this would be a permanent unknown, and the position slot would stay
        occupied for ever.
        """
        trade_id = await bare_trade(uow_factory, world)
        client_order_id = await intent_row(uow_factory, world, trade_id, status=OrderStatus.UNKNOWN)

        report = await reconciler.run_once()
        assert client_order_id in report.accounts[0].never_placed

        async with uow_factory.read_only() as uow:
            order = await uow.orders.get_by_client_id(
                exchange_account_id=world.account.id, client_order_id=client_order_id
            )
            trade = await uow.trades.get(trade_id)
            assert order is not None and trade is not None
            order_status, trade_status = order.status, trade.status

        assert order_status is OrderStatus.NOT_PLACED
        # Nothing filled and every entry settled, so the trade is over and it
        # stops holding the (account, symbol, side) slot.
        assert trade_status is TradeStatus.CANCELLED

    async def test_an_intent_is_left_for_the_executor_not_settled_here(
        self,
        world: World,
        reconciler: Reconciler,
        uow_factory,
    ) -> None:
        """A row committed but not sent yet is not the reconciler's to settle.

        Asking the venue then answers "never heard of it" for an order that is
        about to be sent. Trade 53 (2026-12-08) was cancelled this way, and its
        fill arrived half a second later -- a live position with no active
        trade behind it.
        """
        trade_id = await bare_trade(uow_factory, world)
        client_order_id = await intent_row(uow_factory, world, trade_id, status=OrderStatus.INTENT)

        report = await reconciler.run_once()
        assert client_order_id not in report.accounts[0].never_placed

        async with uow_factory.read_only() as uow:
            order = await uow.orders.get_by_client_id(
                exchange_account_id=world.account.id, client_order_id=client_order_id
            )
            trade = await uow.trades.get(trade_id)
            assert order is not None and trade is not None
            order_status, trade_status = order.status, trade.status

        assert order_status is OrderStatus.INTENT
        assert trade_status is TradeStatus.PENDING

    async def test_an_order_that_did_land_is_recovered_by_our_own_id(
        self,
        world: World,
        reconciler: Reconciler,
        adapter,
        uow_factory,
    ) -> None:
        """The crash after the venue accepted the order and before we wrote it down.

        This is the case the ambiguous timeout produces, and the client order id
        is the only handle we hold. The reference projects let the exchange
        assign the id, so a timeout leaves nothing to look the order up by.
        """
        trade_id = await bare_trade(uow_factory, world)
        client_order_id = await intent_row(uow_factory, world, trade_id, status=OrderStatus.UNKNOWN)
        # The venue really does have it -- placed behind the database's back,
        # exactly as it would be if the process died before the second commit.
        await adapter.place_entry(
            EntryRequest(
                symbol=SYMBOL,
                side=OrderSide.BUY,
                amount=Decimal("0.01"),
                client_order_id=client_order_id,
                order_type=OrderType.MARKET,
                stop_loss=StopSpec(trigger_price=Decimal(70_000)),
            )
        )

        report = await reconciler.run_once()
        assert client_order_id in report.accounts[0].settled

        async with uow_factory.read_only() as uow:
            order = await uow.orders.get_by_client_id(
                exchange_account_id=world.account.id, client_order_id=client_order_id
            )
            trade = await uow.trades.get(trade_id)
            assert order is not None and trade is not None
            filled, status, trade_status = order.filled, order.status, trade.status

        assert status is OrderStatus.FILLED
        assert filled == Decimal("0.01")
        assert trade_status is TradeStatus.OPEN


class TestPositions:
    async def test_a_position_the_venue_has_and_we_do_not_is_adopted(
        self,
        world: World,
        reconciler: Reconciler,
        adapter,
        uow_factory,
    ) -> None:
        """Somebody opened it in the venue's own app.

        Counted, because the exposure limits are computed from rows and a
        position nobody counted is margin the risk engine believes is free.
        Not managed: no ``initial_sl_price``, which is how the watchdog knows
        this is not a position it placed and must not flatten.
        """
        await adapter.place_entry(
            EntryRequest(
                symbol=SYMBOL,
                side=OrderSide.BUY,
                amount=Decimal("0.01"),
                client_order_id="manual-by-hand",
                order_type=OrderType.MARKET,
            )
        )

        report = await reconciler.run_once()
        assert report.accounts[0].adopted == [f"{SYMBOL}/long"]

        async with uow_factory.read_only() as uow:
            trades = list(await uow.trades.get_active_for_account(world.account.id))
            assert len(trades) == 1
            status, initial_sl, filled, notes = (
                trades[0].status,
                trades[0].initial_sl_price,
                trades[0].filled_qty,
                trades[0].notes,
            )

        assert status is TradeStatus.OPEN
        assert initial_sl is None, "the watchdog must not treat this as its own"
        assert filled == Decimal("0.01")
        assert "adopted" in (notes or "")

    async def test_adoption_keeps_the_venue_stop_and_ticket(
        self,
        world: World,
        reconciler: Reconciler,
        adapter,
        uow_factory,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The broker is already holding the stop; the row must say so."""
        snap = PositionSnapshot(
            symbol=SYMBOL,
            side=Side.LONG,
            contracts=Decimal("0.01"),
            entry_price=Decimal("100"),
            ticket="V-1",
            stop_loss=Decimal("95"),
            take_profit=Decimal("110"),
            leverage=5,
        )

        async def positions(symbols=None, fresh=False):
            return (snap,)

        monkeypatch.setattr(adapter, "fetch_positions", positions)
        report = await reconciler.run_once()
        assert report.accounts[0].adopted == [f"{SYMBOL}/long"]

        async with uow_factory.read_only() as uow:
            trade = (await uow.trades.get_active_for_account(world.account.id))[0]
            assert trade.sl_price == Decimal("95")
            assert trade.sl_confirmed is True
            assert trade.initial_sl_price is None, "adopted is still not managed by us"
            assert trade.exchange_position_id == "V-1"

    async def test_an_adopted_position_is_not_announced_as_one_we_opened(
        self,
        world: World,
        reconciler: Reconciler,
        adapter,
        uow_factory,
    ) -> None:
        """Two messages about the same position, one of them untrue.

        The reconciler says "this exists and we did not open it", which is the
        news. A "position opened" alongside it would report a position the owner
        opened by hand in the venue's own app as though this system had placed
        it -- and would imply a stop and a ladder that are not there.
        """
        await adapter.place_entry(
            EntryRequest(
                symbol=SYMBOL,
                side=OrderSide.BUY,
                amount=Decimal("0.01"),
                client_order_id="manual-by-hand",
                order_type=OrderType.MARKET,
            )
        )
        await reconciler.run_once()

        async with uow_factory.read_only() as uow:
            kinds = [row.kind for row in await uow.outbox.list_all()]

        assert NotificationKind.SYSTEM_ERROR in kinds
        assert NotificationKind.POSITION_OPENED not in kinds

    async def test_adoption_happens_once_however_often_it_sweeps(
        self,
        world: World,
        reconciler: Reconciler,
        adapter,
        uow_factory,
    ) -> None:
        await adapter.place_entry(
            EntryRequest(
                symbol=SYMBOL,
                side=OrderSide.BUY,
                amount=Decimal("0.01"),
                client_order_id="manual-by-hand",
                order_type=OrderType.MARKET,
            )
        )
        await reconciler.run_once()
        second = await reconciler.run_once()

        assert second.accounts[0].adopted == []
        async with uow_factory.read_only() as uow:
            assert len(list(await uow.trades.get_active_for_account(world.account.id))) == 1

    async def test_a_second_stranger_on_the_same_slot_is_announced_too(
        self,
        world: World,
        reconciler: Reconciler,
        adapter,
        market,
        uow_factory,
    ) -> None:
        """The key was the slot, so only the first position ever adopted on it said so."""
        for n in range(2):
            market.prices[SYMBOL] = market.prices[SYMBOL] + Decimal(100)
            await adapter.place_entry(
                EntryRequest(
                    symbol=SYMBOL,
                    side=OrderSide.BUY,
                    amount=Decimal("0.01"),
                    client_order_id=f"by-hand-{n}",
                    order_type=OrderType.MARKET,
                )
            )
            await reconciler.run_once()
            await adapter.close_position(
                SYMBOL, Side.LONG, client_order_id=f"closed-by-hand-{n}", amount=Decimal("0.01")
            )
            await reconciler.run_once()
            await reconciler.run_once()

        async with uow_factory.read_only() as uow:
            adopted = [
                row
                for row in await uow.outbox.list_all()
                if row.kind is NotificationKind.SYSTEM_ERROR
                and row.payload.get("kind") == "adopted_position"
            ]
        assert len(adopted) == 2

    async def test_a_stop_that_fired_while_we_were_down_is_recorded(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        reconciler: Reconciler,
        adapter,
        market,
        uow_factory,
    ) -> None:
        """The stop fired while nothing was listening.

        The XT reference cannot notice this at all: its table says open for
        ever. Here the order is ours, so the sweep settles it by id and the
        exit reason is the real one rather than a shrug -- which is the payoff
        of retiring the entry's attached stop once ours is live. When two stops
        sat at the same price, whichever the venue happened to trigger decided
        whether this system could account for its own exit.
        """
        opened = (await executor.open_trade((await world.signal()).id, world.route))[0]
        trade_id = opened.trade_id or 0
        await brackets.sync(trade_id)

        market.prices[SYMBOL] = Decimal(69_000)
        await adapter.poll(SYMBOL)
        assert not await adapter.fetch_positions()

        async with uow_factory.read_only() as uow:
            before = await uow.trades.get(trade_id)
            assert before is not None
            assert before.status is TradeStatus.OPEN

        await reconciler.run_once()

        async with uow_factory.read_only() as uow:
            after = await uow.trades.get(trade_id)
            assert after is not None
            status, reason, remaining = after.status, after.exit_reason, after.remaining_qty

        assert status is TradeStatus.CLOSED
        assert remaining == Decimal(0)
        assert reason is ExitReason.SL

    async def test_a_position_closed_by_someone_else_is_priced_from_the_venue(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        reconciler: Reconciler,
        adapter,
        uow_factory,
    ) -> None:
        """Flattened in the venue's own app, by an order that is not ours.

        The venue's executions say what happened, so they are booked: a close
        at the venue's price, with its fee, on the first sweep -- evidence, not
        an empty answer, so there is nothing to wait for. It used to be closed
        as ``reconciled`` with a P&L of zero, which is how trades 26 and 51 on
        the client's account lost about 980 VST between them from every report.
        """
        opened = (await executor.open_trade((await world.signal()).id, world.route))[0]
        trade_id = opened.trade_id or 0
        await brackets.sync(trade_id)

        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            side, qty = trade.side, trade.remaining_qty
        await adapter.close_position(SYMBOL, side, client_order_id="closed-by-hand", amount=qty)
        assert not await adapter.fetch_positions()

        report = await reconciler.run_once()
        assert trade_id in report.accounts[0].closed_out

        async with uow_factory.read_only() as uow:
            after = await uow.trades.get(trade_id)
            assert after is not None
            status, reason, remaining = after.status, after.exit_reason, after.remaining_qty
            pnl, entry = after.realized_pnl, after.avg_entry_price
            booked = [
                (order.filled, order.avg_fill_price)
                for order in await uow.orders.for_trade(trade_id)
                if (order.request_payload or {}).get("source") == "venue"
            ]

        assert status is TradeStatus.CLOSED
        assert remaining == Decimal(0)
        assert reason is ExitReason.MANUAL
        assert len(booked) == 1 and booked[0][0] == qty
        exit_price = booked[0][1]
        assert exit_price is not None and entry is not None
        assert (
            pnl == (exit_price - entry) * qty if side is Side.LONG else (entry - exit_price) * qty
        )

    async def test_with_no_executions_to_go_on_it_waits_and_says_reconciled(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        reconciler: Reconciler,
        adapter,
        uow_factory,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """No evidence of how it closed: two sweeps, and the honest label.

        A guess here becomes a stop-loss count that never happened.
        """
        opened = (await executor.open_trade((await world.signal()).id, world.route))[0]
        trade_id = opened.trade_id or 0
        await brackets.sync(trade_id)

        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            side, qty = trade.side, trade.remaining_qty
        await adapter.close_position(SYMBOL, side, client_order_id="closed-by-hand", amount=qty)

        async def nothing(symbol=None, since=None):
            return ()

        monkeypatch.setattr(adapter, "fetch_my_trades", nothing)

        first = await reconciler.run_once()
        assert trade_id not in first.accounts[0].closed_out, "one missing answer is not enough"
        report = await reconciler.run_once()
        assert trade_id in report.accounts[0].closed_out

        async with uow_factory.read_only() as uow:
            after = await uow.trades.get(trade_id)
            assert after is not None
            status, reason = after.status, after.exit_reason

        assert status is TradeStatus.CLOSED
        assert reason is ExitReason.RECONCILED

    async def test_a_stop_the_venue_attached_is_booked_as_the_stop(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        reconciler: Reconciler,
        adapter,
        uow_factory,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """BingX: the entry's attached stop fired, and ours was cancelled.

        The execution carries the venue's order type, ``STOP``, and no client
        id. It is the trade's stop, so it counts as one -- a loss, with the
        venue's price and fee -- rather than as a hand close or as nothing.
        """
        opened = (await executor.open_trade((await world.signal()).id, world.route))[0]
        trade_id = opened.trade_id or 0
        await brackets.sync(trade_id)

        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            side, qty, entry = trade.side, trade.remaining_qty, trade.avg_entry_price
            stop = trade.sl_price
        assert entry is not None and stop is not None
        await adapter.close_position(SYMBOL, side, client_order_id="venue-stop", amount=qty)

        real = adapter.fetch_my_trades

        async def as_venue_stop(symbol=None, since=None):
            fills = await real(symbol, since)
            return tuple(
                replace(
                    fill,
                    client_order_id=None,
                    price=stop,
                    venue_order_type="STOP",
                    # The venue's execution is the source of the money, so the
                    # fake has to be internally consistent: a stop at ``stop``
                    # made this much on this many contracts. The old test let
                    # the price move to the stop while leaving the paper fill's
                    # P&L at the market price it really closed at.
                    realized_pnl=(stop - entry)
                    * fill.amount
                    * (Decimal(-1) if side is Side.SHORT else Decimal(1)),
                )
                if fill.client_order_id == "venue-stop"
                else fill
                for fill in fills
            )

        monkeypatch.setattr(adapter, "fetch_my_trades", as_venue_stop)
        report = await reconciler.run_once()
        assert trade_id in report.accounts[0].closed_out

        async with uow_factory.read_only() as uow:
            after = await uow.trades.get(trade_id)
            assert after is not None
            reason, pnl = after.exit_reason, after.realized_pnl

        assert reason is ExitReason.SL
        assert pnl == (stop - entry) * qty if side is Side.LONG else (entry - stop) * qty


class TestVenueDeals:
    """The broker's own executions are the record of what happened.

    MT5 has no fill stream. A take-profit or stop attached to the position
    closes it with a deal, and the deal is the only place the price, profit and
    reason exist -- trade 41 took +10.17 on 2026-12-08 and was reported as a
    reconciled close with a zero P&L.
    """

    async def test_a_broker_target_prices_the_close_and_fills_its_rung(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        reconciler: Reconciler,
        adapter,
        uow_factory,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        opened = (
            await executor.open_trade(
                (await world.signal(tps=["74000", "76000", "78000"])).id, world.route
            )
        )[0]
        trade_id = opened.trade_id or 0
        await brackets.sync(trade_id)

        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            qty, side = trade.remaining_qty, trade.side
            target = max(
                (leg for leg in await uow.trades.legs(trade_id) if leg.kind is LegKind.TP),
                key=lambda leg: leg.leg_index,
            )
            target_id, target_price = target.id, target.target_price
        assert target_price is not None

        # The venue's position closes, and its own stop/target orders go with
        # it. This is the execution the broker will report as a deal.
        await adapter.close_position(SYMBOL, side, client_order_id="venue-tp", amount=qty)
        real = adapter.fetch_my_trades
        ticket = "BROKER-41"

        async def as_broker_target(symbol=None, since=None):
            fills = await real(symbol, since)
            return tuple(
                replace(
                    fill,
                    client_order_id=None,
                    position_id=ticket,
                    price=target_price,
                    venue_order_type="TAKE_PROFIT",
                    realized_pnl=(
                        Decimal("12.5") if fill.client_order_id == "venue-tp" else fill.realized_pnl
                    ),
                )
                for fill in fills
            )

        async with uow_factory() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            trade.exchange_position_id = ticket

        monkeypatch.setattr(adapter, "fetch_my_trades", as_broker_target)
        monkeypatch.setattr(adapter, "code", "mt5")

        report = await reconciler.run_once()
        assert trade_id in report.accounts[0].closed_out

        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            reason, pnl = trade.exit_reason, trade.realized_pnl
            leg_states = {leg.id: leg.status for leg in await uow.trades.legs(trade_id)}
            closed_payload = dict(
                (
                    await uow.session.execute(
                        select(NotificationOutbox).where(
                            NotificationOutbox.dedupe_key == f"closed:{trade_id}"
                        )
                    )
                )
                .scalar_one()
                .payload
            )

        assert reason is ExitReason.TP
        assert pnl == Decimal("12.5"), "the venue's profit, not our arithmetic"
        assert leg_states[target_id] is LegStatus.FILLED
        assert closed_payload["exit_reason"] == "tp"
        assert Decimal(closed_payload["realized_pnl"]) == Decimal("12.5")

    async def test_a_full_manual_close_is_announced_from_the_deal_report(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        reconciler: Reconciler,
        adapter,
        pool,
        uow_factory,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """MT5 has no stream, and a full close is not announced by the closer.

        The close sets the trade CLOSED and returns, waiting for a stream event
        that MT5 never sends. The deal pass is the first moment the trade has a
        real P&L, so it must send the ordinary close message -- not a
        "correction" to a message nobody received.
        """
        opened = (await executor.open_trade((await world.signal()).id, world.route))[0]
        trade_id = opened.trade_id or 0
        await brackets.sync(trade_id)
        result = await Closer(uow_factory, pool, brackets).close(trade_id, percent=Decimal(100))
        assert result.accepted

        real = adapter.fetch_my_trades
        ticket = "BROKER-MANUAL-1"

        async def as_broker_deals(symbol=None, since=None):
            fills = await real(symbol, since)
            return tuple(
                replace(
                    fill,
                    position_id=ticket,
                    realized_pnl=(
                        Decimal("7")
                        if fill.client_order_id == result.client_order_id
                        else fill.realized_pnl
                    ),
                )
                for fill in fills
            )

        async with uow_factory() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            trade.exchange_position_id = ticket

        monkeypatch.setattr(adapter, "fetch_my_trades", as_broker_deals)
        monkeypatch.setattr(adapter, "code", "mt5")

        await reconciler.run_once()

        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            pnl = trade.realized_pnl
            rows = (
                (
                    await uow.session.execute(
                        select(NotificationOutbox).where(
                            NotificationOutbox.dedupe_key.in_(
                                [f"closed:{trade_id}", f"closed-revised:{trade_id}"]
                            )
                        )
                    )
                )
                .scalars()
                .all()
            )
            keys = {row.dedupe_key: dict(row.payload) for row in rows}

        assert pnl == Decimal("7")
        assert set(keys) == {f"closed:{trade_id}"}, "one message, the ordinary one"
        assert "revised" not in keys[f"closed:{trade_id}"]

    async def test_a_reconciled_close_is_repaired_from_the_deal_history(
        self,
        world: World,
        reconciler: Reconciler,
        adapter,
        uow_factory,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The row already said "reconciled, 0"; the deals say "target, +5".

        This is trade 41's shape. The correction must rewrite the reason and
        the money and send one revised notice -- the original close message
        cannot be edited, and its dedupe key is already spent.
        """
        trade_id = await bare_trade(
            uow_factory,
            world,
            status=TradeStatus.CLOSED,
            exit_reason=ExitReason.RECONCILED,
            filled_qty=Decimal("0.01"),
            closed_qty=Decimal("0.01"),
            avg_entry_price=Decimal("100"),
            exchange_position_id="BROKER-OLD-1",
            opened_at=utcnow() - dt.timedelta(hours=2),
            closed_at=utcnow() - dt.timedelta(hours=1),
        )
        async with uow_factory() as uow:
            uow.orders.add(
                ExchangeOrder(
                    trade_id=trade_id,
                    exchange_account_id=world.account.id,
                    client_order_id="sst-old-entry-1-deadbeef",
                    exchange_order_id="venue-old-entry",
                    symbol=SYMBOL,
                    purpose=OrderPurpose.ENTRY,
                    order_type=OrderType.MARKET,
                    side=OrderSide.BUY,
                    amount=Decimal("0.01"),
                    filled=Decimal("0.01"),
                    avg_fill_price=Decimal("100"),
                    status=OrderStatus.FILLED,
                )
            )

        deal = FillSnapshot(
            exchange_trade_id="deal-old-1",
            exchange_order_id="venue-old-tp",
            client_order_id=None,
            symbol=SYMBOL,
            side=OrderSide.SELL,
            price=Decimal("105"),
            amount=Decimal("0.01"),
            fee=Decimal("0.01"),
            realized_pnl=Decimal("5"),
            timestamp=utcnow() - dt.timedelta(minutes=50),
            position_side=Side.LONG,
            position_id="BROKER-OLD-1",
            venue_order_type="TAKE_PROFIT",
        )

        async def deals(symbol=None, since=None):
            return (deal,)

        monkeypatch.setattr(adapter, "fetch_my_trades", deals)
        monkeypatch.setattr(adapter, "code", "mt5")

        await reconciler.run_once()

        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            reason, pnl = trade.exit_reason, trade.realized_pnl
            revised_payload = dict(
                (
                    await uow.session.execute(
                        select(NotificationOutbox).where(
                            NotificationOutbox.dedupe_key == f"closed-revised:{trade_id}"
                        )
                    )
                )
                .scalar_one()
                .payload
            )

        assert reason is ExitReason.TP
        assert pnl == Decimal("5")
        assert revised_payload["revised"] is True
        assert revised_payload["exit_reason"] == "tp"


class TestLateEntryFill:
    async def test_a_cancelled_entry_that_filled_is_reopened_and_announced(
        self,
        world: World,
        reconciler: Reconciler,
        adapter,
        uow_factory,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Trade 53: cancelled at :48.340, filled at :48.559.

        The row said cancelled with no quantity closed, and the venue held a
        protected position. Reopening is the only truthful repair, and the owner
        must be told because no "position opened" message was ever sent.
        """
        trade_id = await bare_trade(
            uow_factory,
            world,
            status=TradeStatus.CANCELLED,
            filled_qty=Decimal("0.03"),
            avg_entry_price=Decimal("100"),
            sl_price=Decimal("95"),
            initial_sl_price=Decimal("95"),
            exchange_position_id="V-53",
            opened_at=utcnow(),
        )
        async with uow_factory() as uow:
            uow.orders.add(
                ExchangeOrder(
                    trade_id=trade_id,
                    exchange_account_id=world.account.id,
                    client_order_id="sst-53-entry-1-deadbeef",
                    exchange_order_id="V-53",
                    symbol=SYMBOL,
                    purpose=OrderPurpose.ENTRY,
                    order_type=OrderType.MARKET,
                    side=OrderSide.BUY,
                    amount=Decimal("0.03"),
                    filled=Decimal("0.03"),
                    avg_fill_price=Decimal("100"),
                    status=OrderStatus.FILLED,
                )
            )
        snap = PositionSnapshot(
            symbol=SYMBOL,
            side=Side.LONG,
            contracts=Decimal("0.03"),
            entry_price=Decimal("100"),
            ticket="V-53",
            stop_loss=Decimal("95"),
        )

        async def positions(symbols=None, fresh=False):
            return (snap,)

        monkeypatch.setattr(adapter, "fetch_positions", positions)
        report = await reconciler.run_once()

        assert trade_id in report.accounts[0].revived
        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            status = trade.status
            payload = dict(
                (
                    await uow.session.execute(
                        select(NotificationOutbox).where(
                            NotificationOutbox.dedupe_key == f"late_fill:{trade_id}"
                        )
                    )
                )
                .scalar_one()
                .payload
            )
            active = list(await uow.trades.get_active_for_account(world.account.id))

        assert status is TradeStatus.OPEN
        assert payload["kind"] == "late_entry_fill"
        assert len(active) == 1, "reopened, not duplicated"

        # A second sweep sees the same active trade and changes nothing.
        await reconciler.run_once()
        async with uow_factory.read_only() as uow:
            active = list(await uow.trades.get_active_for_account(world.account.id))
        assert len(active) == 1


class TestCancelledEntryThatClosed:
    async def test_a_cancelled_entry_that_filled_and_hit_its_target_is_priced(
        self,
        world: World,
        reconciler: Reconciler,
        adapter,
        uow_factory,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Trade 53's full story: cancelled, filled, then the target hit.

        The row says cancelled and nothing closed; the deals say the position
        opened at 100 and the broker's target closed it at 105. Reopening on
        the entry deal and booking the close is what turns that into "target
        reached, +5" instead of silence.
        """
        trade_id = await bare_trade(
            uow_factory,
            world,
            status=TradeStatus.CANCELLED,
            filled_qty=Decimal("0.01"),
            avg_entry_price=Decimal("100"),
            sl_price=Decimal("95"),
            initial_sl_price=Decimal("95"),
            exchange_position_id="V-54",
            opened_at=utcnow() - dt.timedelta(hours=2),
        )
        async with uow_factory() as uow:
            uow.orders.add(
                ExchangeOrder(
                    trade_id=trade_id,
                    exchange_account_id=world.account.id,
                    client_order_id="sst-54-entry-1-deadbeef",
                    exchange_order_id="V-54",
                    symbol=SYMBOL,
                    purpose=OrderPurpose.ENTRY,
                    order_type=OrderType.MARKET,
                    side=OrderSide.BUY,
                    amount=Decimal("0.01"),
                    filled=Decimal("0.01"),
                    avg_fill_price=Decimal("100"),
                    status=OrderStatus.FILLED,
                )
            )
        entry = FillSnapshot(
            exchange_trade_id="deal-54-entry",
            exchange_order_id="V-54",
            client_order_id=None,
            symbol=SYMBOL,
            side=OrderSide.BUY,
            price=Decimal("100"),
            amount=Decimal("0.01"),
            realized_pnl=Decimal("0"),
            timestamp=utcnow() - dt.timedelta(hours=1),
            position_side=Side.LONG,
            position_id="V-54",
            venue_order_type="MARKET",
        )
        close = FillSnapshot(
            exchange_trade_id="deal-54-tp",
            exchange_order_id="venue-54-tp",
            client_order_id=None,
            symbol=SYMBOL,
            side=OrderSide.SELL,
            price=Decimal("105"),
            amount=Decimal("0.01"),
            fee=Decimal("0.01"),
            realized_pnl=Decimal("5"),
            timestamp=utcnow() - dt.timedelta(minutes=30),
            position_side=Side.LONG,
            position_id="V-54",
            venue_order_type="TAKE_PROFIT",
        )

        async def deals(symbol=None, since=None):
            return (entry, close)

        monkeypatch.setattr(adapter, "fetch_my_trades", deals)
        monkeypatch.setattr(adapter, "code", "mt5")
        await reconciler.run_once()

        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            status, reason, pnl = trade.status, trade.exit_reason, trade.realized_pnl
            keys = {
                row.dedupe_key
                for row in (
                    await uow.session.execute(
                        select(NotificationOutbox).where(
                            NotificationOutbox.dedupe_key.in_(
                                [f"late_fill:{trade_id}", f"closed:{trade_id}"]
                            )
                        )
                    )
                )
                .scalars()
                .all()
            }

        assert status is TradeStatus.CLOSED
        assert reason is ExitReason.TP
        assert pnl == Decimal("5")
        assert keys == {f"late_fill:{trade_id}", f"closed:{trade_id}"}


class TestDuplicateAdoption:
    async def test_a_ticket_any_trade_has_claimed_is_never_adopted_twice(
        self,
        world: World,
        reconciler: Reconciler,
        adapter,
        uow_factory,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Trade 46 was trade 45's own remainder, adopted a second later.

        The close request writes the row first; the venue fills it a moment
        later. A sweep in that window still sees the position, and the old
        check only looked at *active* tickets.
        """
        await bare_trade(
            uow_factory,
            world,
            status=TradeStatus.CLOSED,
            filled_qty=Decimal("0.03"),
            closed_qty=Decimal("0.03"),
            exchange_position_id="V-46",
        )
        snap = PositionSnapshot(
            symbol=SYMBOL,
            side=Side.LONG,
            contracts=Decimal("0.03"),
            entry_price=Decimal("100"),
            ticket="V-46",
        )

        async def positions(symbols=None, fresh=False):
            return (snap,)

        monkeypatch.setattr(adapter, "fetch_positions", positions)
        report = await reconciler.run_once()

        assert report.accounts[0].adopted == []
        async with uow_factory.read_only() as uow:
            active = list(await uow.trades.get_active_for_account(world.account.id))
        assert active == []


async def managed_trade(world: World, executor: Executor, brackets: BracketManager) -> int:
    """A trade this system opened, with its stop and targets on the venue."""
    opened = (await executor.open_trade((await world.signal()).id, world.route))[0]
    await brackets.sync(opened.trade_id or 0)
    return opened.trade_id or 0


class TestAPositionListThatLies:
    """The venue's position list came back without a position that was there.

    On the client's demo account, 2026-09-14, during a BingX network fault. One
    sweep closed a managed BTC long as reconciled and told the owner it had
    closed; the next sweep saw the position again and adopted it as a
    stranger's -- no ladder, and a watchdog that skips it.
    """

    async def test_one_empty_answer_closes_nothing_and_adopts_nothing(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        reconciler: Reconciler,
        adapter,
        uow_factory,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        trade_id = await managed_trade(world, executor, brackets)
        real = adapter.fetch_positions
        lying = True

        async def positions(symbols=None):
            return () if lying else await real(symbols)

        monkeypatch.setattr(adapter, "fetch_positions", positions)
        first = await reconciler.run_once()
        lying = False
        second = await reconciler.run_once()

        assert trade_id not in first.accounts[0].closed_out
        assert second.accounts[0].adopted == []
        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            status = trade.status
            active = await uow.trades.count_active_for_account(world.account.id)
            kinds = [row.kind for row in await uow.outbox.list_all()]
        assert status is TradeStatus.OPEN
        assert active == 1
        assert NotificationKind.POSITION_CLOSED not in kinds
        assert NotificationKind.SYSTEM_ERROR not in kinds

    async def test_a_list_that_keeps_lying_is_checked_against_the_symbol(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        reconciler: Reconciler,
        adapter,
        uow_factory,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Two sweeps miss it, and the question about that one symbol finds it."""
        trade_id = await managed_trade(world, executor, brackets)
        real = adapter.fetch_positions

        async def positions(symbols=None):
            return await real(symbols) if symbols else ()

        monkeypatch.setattr(adapter, "fetch_positions", positions)
        for _ in range(3):
            report = await reconciler.run_once()
            assert trade_id not in report.accounts[0].closed_out

        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            assert trade.status is TradeStatus.OPEN

    async def test_a_position_closed_out_by_mistake_is_reopened_not_adopted(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        reconciler: Reconciler,
        uow_factory,
    ) -> None:
        """The state the client's account was left in: #5 closed, its position live."""
        trade_id = await managed_trade(world, executor, brackets)
        async with uow_factory() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            trade.status = TradeStatus.CLOSED
            trade.closed_qty = trade.filled_qty
            trade.closed_at = utcnow()
            trade.exit_reason = ExitReason.RECONCILED
            await uow.outbox.enqueue(
                kind=NotificationKind.POSITION_CLOSED,
                payload={"trade_id": trade_id, "reconciled": True},
                dedupe_key=f"closed:{trade_id}",
            )

        report = await reconciler.run_once()

        async with uow_factory() as uow:
            # The false message must not swallow the true one, the day it comes.
            again = await uow.outbox.enqueue(
                kind=NotificationKind.POSITION_CLOSED,
                payload={"trade_id": trade_id},
                dedupe_key=f"closed:{trade_id}",
            )
        assert again is not None, "the close key is free again after the revive"
        assert report.accounts[0].revived == [trade_id]
        assert report.accounts[0].adopted == []
        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            status, closed_qty, exit_reason = trade.status, trade.closed_qty, trade.exit_reason
            active = await uow.trades.count_active_for_account(world.account.id)
            payloads = [
                row.payload
                for row in await uow.outbox.list_all()
                if row.kind is NotificationKind.SYSTEM_ERROR
            ]
        assert status is TradeStatus.OPEN
        assert closed_qty == Decimal(0)
        assert exit_reason is None
        assert active == 1
        assert [p["kind"] for p in payloads] == ["revived_position"]

    async def test_a_position_opened_by_hand_after_a_close_out_is_still_adopted(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        reconciler: Reconciler,
        adapter,
        market,
        uow_factory,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Same slot, a different entry: somebody else's position, not ours back.

        With no executions to price the close, so that it is closed as
        ``reconciled`` -- the only kind of close the revive window applies to.
        """
        trade_id = await managed_trade(world, executor, brackets)
        async with uow_factory() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            side, qty = trade.side, trade.remaining_qty
        await adapter.close_position(SYMBOL, side, client_order_id="closed-by-hand", amount=qty)

        async def nothing(symbol=None, since=None):
            return ()

        monkeypatch.setattr(adapter, "fetch_my_trades", nothing)
        await reconciler.run_once()
        closed = await reconciler.run_once()
        assert trade_id in closed.accounts[0].closed_out

        market.prices[SYMBOL] = market.prices[SYMBOL] + Decimal(500)
        await adapter.place_entry(
            EntryRequest(
                symbol=SYMBOL,
                side=OrderSide.BUY,
                amount=Decimal("0.01"),
                client_order_id="manual-by-hand",
                order_type=OrderType.MARKET,
            )
        )
        report = await reconciler.run_once()

        assert report.accounts[0].revived == []
        assert report.accounts[0].adopted == [f"{SYMBOL}/long"]


class TestOrphans:
    async def test_our_order_for_a_dead_trade_is_cancelled(
        self,
        world: World,
        reconciler: Reconciler,
        adapter,
    ) -> None:
        """An order carrying our prefix that no live trade claims."""
        orphan = make_client_order_id(
            trade_id=999_999, purpose=OrderPurpose.ENTRY, leg=1, nonce="0badcafe"
        )
        await adapter.place_entry(
            EntryRequest(
                symbol=SYMBOL,
                side=OrderSide.BUY,
                amount=Decimal("0.01"),
                client_order_id=orphan,
                order_type=OrderType.LIMIT,
                price=Decimal(60_000),  # far below: it rests rather than filling
            )
        )

        report = await reconciler.run_once()
        assert orphan in report.accounts[0].cancelled_orphans
        assert not await adapter.fetch_open_orders(SYMBOL)

    async def test_an_order_the_owner_placed_by_hand_is_never_touched(
        self,
        reconciler: Reconciler,
        adapter,
    ) -> None:
        """No prefix, not ours, not our decision. Somebody meant that order."""
        await adapter.place_entry(
            EntryRequest(
                symbol=SYMBOL,
                side=OrderSide.BUY,
                amount=Decimal("0.01"),
                client_order_id="my-own-limit",
                order_type=OrderType.LIMIT,
                price=Decimal(60_000),
            )
        )

        report = await reconciler.run_once()
        assert report.accounts[0].cancelled_orphans == []
        assert len(await adapter.fetch_open_orders(SYMBOL)) == 1


class TestQuiet:
    async def test_a_healthy_account_reconciles_to_nothing(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        reconciler: Reconciler,
    ) -> None:
        """The normal answer, and the one that has to stay cheap: a sweep that
        finds a healthy account changes nothing and says so."""
        opened = (await executor.open_trade((await world.signal()).id, world.route))[0]
        await brackets.sync(opened.trade_id or 0)

        report = await reconciler.run_once()
        assert report.clean, report.accounts[0]


class TestUnsettleable:
    """A trade nothing could ever settle.

    The close-out arm first filtered on ``filled_qty > 0``, meaning to skip a
    trade whose entry had simply not filled. That is the right intent and the
    wrong predicate: an adopted position has no entry orders, so a recomputation
    can never move it out of an active status either, and it would have held its
    (account, symbol, side) slot for ever. The predicate is now "still waiting on
    an entry", which is what was meant.
    """

    async def test_an_adopted_position_that_closed_is_settled(
        self, world: World, reconciler: Reconciler, adapter, uow_factory
    ) -> None:
        await adapter.place_entry(
            EntryRequest(
                symbol=SYMBOL,
                side=OrderSide.BUY,
                amount=Decimal("0.01"),
                client_order_id="manual-by-hand",
                order_type=OrderType.MARKET,
            )
        )
        await reconciler.run_once()

        async with uow_factory.read_only() as uow:
            adopted = list(await uow.trades.get_active_for_account(world.account.id))
            assert len(adopted) == 1
            trade_id, side, qty = adopted[0].id, adopted[0].side, adopted[0].filled_qty
        assert qty == Decimal("0.01"), "adoption records the venue's quantity"

        await adapter.close_position(SYMBOL, side, client_order_id="also-by-hand", amount=qty)
        # One sweep: the venue's executions price the close, so there is no
        # second answer to wait for.
        report = await reconciler.run_once()

        assert trade_id in report.accounts[0].closed_out
        async with uow_factory.read_only() as uow:
            assert await uow.trades.count_active_for_account(world.account.id) == 0

    async def test_a_trade_still_waiting_on_its_entry_is_left_to_the_expiry_sweep(
        self, world: World, executor: Executor, reconciler: Reconciler, uow_factory
    ) -> None:
        """The case the original predicate was protecting, and it still holds."""
        world.profile.order_type = EntryOrderType.LIMIT
        await world.session.flush()

        opened = (
            await executor.open_trade(
                (await world.signal(entries=["60000"], stop="55000", tps=["65000"])).id,
                world.route,
            )
        )[0]
        report = await reconciler.run_once()

        assert opened.trade_id not in report.accounts[0].closed_out
        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(opened.trade_id or 0)
            assert trade is not None
            assert trade.status is not TradeStatus.CLOSED

    @pytest.mark.parametrize("status", [OrderStatus.INTENT, OrderStatus.SUBMITTING])
    async def test_an_entry_still_being_sent_is_not_a_vanished_position(
        self, world: World, reconciler: Reconciler, uow_factory, status: OrderStatus
    ) -> None:
        """The race the client's demo account lost, 2026-09-14.

        The executor writes the entry row, submits it, and records the answer a
        second later. A sweep landing in that second saw an entry that had not
        been "sent", a venue with no position, and closed the trade as
        reconciled -- while its limit order went on resting at the venue for a
        trade the books called closed, and the owner was told a position that
        never existed had closed.
        """
        trade_id = await bare_trade(uow_factory, world)
        await intent_row(uow_factory, world, trade_id, status=status)

        report = await reconciler.run_once()

        assert trade_id not in report.accounts[0].closed_out
        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            assert trade.status is not TradeStatus.CLOSED
            kinds = [row.kind for row in await uow.outbox.list_all()]
        assert NotificationKind.POSITION_CLOSED not in kinds

    async def test_a_trade_that_bought_nothing_is_never_closed_as_vanished(
        self, world: World, reconciler: Reconciler, uow_factory
    ) -> None:
        """A flat venue says nothing about a position that was never opened."""
        trade_id = await bare_trade(uow_factory, world, status=TradeStatus.OPENING)

        report = await reconciler.run_once()

        assert trade_id not in report.accounts[0].closed_out


class TestRebookingAnOldCloseOut:
    """Trades 26 and 51: closed as reconciled with nothing, before the booking."""

    async def test_a_zero_close_is_priced_from_the_venue_afterwards(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        reconciler: Reconciler,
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
            side, qty = trade.side, trade.remaining_qty
        await adapter.close_position(SYMBOL, side, client_order_id="closed-by-hand", amount=qty)

        real = adapter.fetch_my_trades

        async def blind(symbol=None, since=None):
            return ()

        monkeypatch.setattr(adapter, "fetch_my_trades", blind)
        await reconciler.run_once()
        await reconciler.run_once()
        async with uow_factory.read_only() as uow:
            before = await uow.trades.get(trade_id)
            assert before is not None
            assert before.exit_reason is ExitReason.RECONCILED

        monkeypatch.setattr(adapter, "fetch_my_trades", real)
        assert await reconciler.rebook(trade_id) is OrderPurpose.CLOSE
        assert await reconciler.rebook(trade_id) is None, "a second run changes nothing"

        async with uow_factory.read_only() as uow:
            after = await uow.trades.get(trade_id)
            assert after is not None
            reason, status = after.exit_reason, after.status
        assert status is TradeStatus.CLOSED
        assert reason is ExitReason.MANUAL


class TestAPoisonedLeg:
    """The client's wedged positions, October 2026.

    The stop closed a position under two generations of orders on one SL leg;
    the leg's summed fills passed its planned quantity, the row's own CHECK
    killed every account sweep at that flush, and the trade -- and every other
    position on the account -- sat frozen for days while each sweep died on
    the same row (trades 314, 317, 318).
    """

    async def test_a_poisoned_leg_closes_out_and_the_sweep_survives(
        self, world: World, reconciler: Reconciler, uow_factory
    ) -> None:
        from src.db.base import utcnow
        from src.db.models.order import ExchangeOrder
        from src.db.models.trade import PositionLeg
        from src.domain.enums import LegKind, LegStatus

        trade_id = await bare_trade(
            uow_factory,
            world,
            status=TradeStatus.SCALING_OUT,
            filled_qty=Decimal("48309"),
            avg_entry_price=Decimal("0.05"),
            opened_at=utcnow(),
        )
        async with uow_factory() as uow:
            leg = PositionLeg(
                trade_id=trade_id,
                kind=LegKind.SL,
                leg_index=1,
                target_price=Decimal("0.0435"),
                planned_qty=Decimal("24780"),
                status=LegStatus.ACTIVE,
            )
            uow.session.add(leg)
            await uow.flush()
            for index, filled in enumerate((Decimal("23529"), Decimal("24780")), start=1):
                uow.orders.add(
                    ExchangeOrder(
                        trade_id=trade_id,
                        exchange_account_id=world.account.id,
                        client_order_id=make_client_order_id(
                            trade_id=trade_id,
                            purpose=OrderPurpose.SL,
                            leg=index,
                            nonce=f"deadbe{index}",
                        ),
                        symbol=SYMBOL,
                        purpose=OrderPurpose.SL,
                        order_type=OrderType.STOP_MARKET,
                        side=OrderSide.SELL,
                        reduce_only=True,
                        amount=Decimal("24780"),
                        filled=filled,
                        status=OrderStatus.FILLED,
                        position_leg_id=leg.id,
                    )
                )

        report = await reconciler.run_once()

        assert report.accounts[0].error is None, "the sweep must survive its own worst row"
        assert trade_id in report.accounts[0].closed_out
        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            assert trade.status is TradeStatus.CLOSED
            assert trade.closed_qty == Decimal("48309")
            legs = await uow.trades.legs(trade_id)
            assert legs[0].planned_qty == Decimal("48309")
