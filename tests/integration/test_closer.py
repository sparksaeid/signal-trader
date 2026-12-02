"""Owner-initiated exits, stop edits, and the expiry sweep.

Every operation here is reached from the Mini App, the bot or the watchdog --
never from a channel. The client's instruction of 2026-08-24 is that
channel-side management messages are not acted on, and the first test in this
file is the one that proves it.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from src.domain.enums import (
    UNSETTLED_ORDER_STATUSES,
    AuditActor,
    EntryOrderType,
    ExitReason,
    NotificationKind,
    OrderPurpose,
    OrderStatus,
    OrderType,
    Side,
    SignalType,
    TradeStatus,
)
from src.trading.bracket import BracketManager
from src.trading.closer import Closer
from src.trading.executor import Executor
from tests.support.world import SYMBOL, World

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.fixture
def closer(uow_factory, pool, brackets, locks) -> Closer:
    # `locks` is the shared table, exactly as `application.py` wires it. Built
    # with its own, this fixture could not see the close-path deadlock at all.
    return Closer(uow_factory, pool, brackets, locks=locks)


async def open_position(executor: Executor, brackets: BracketManager, world: World) -> int:
    opened = (await executor.open_trade((await world.signal()).id, world.route))[0]
    assert opened.opened, opened.detail
    trade_id = opened.trade_id or 0
    await brackets.sync(trade_id)
    return trade_id


class TestChannelManagementIsRefused:
    @pytest.mark.parametrize(
        "kind",
        [SignalType.CLOSE, SignalType.PARTIAL_CLOSE, SignalType.UPDATE_SL, SignalType.CANCEL],
    )
    async def test_a_management_message_never_becomes_an_order(
        self, world: World, executor: Executor, uow_factory, adapter, kind: SignalType
    ) -> None:
        """The client's standing instruction, held in code rather than in a note.

        Refused before any row exists rather than by a gate: these are the most
        common kind of message in these channels, and a denial row for each
        would turn ordinary traffic into a backlog of refusals nobody wants to
        read.
        """
        signal = await world.signal()
        signal.signal_type = kind
        await world.session.flush()

        assert await executor.execute_signal(signal.id) == []
        async with uow_factory.read_only() as uow:
            assert await uow.trades.count() == 0
        assert not await adapter.fetch_positions()

    async def test_an_open_signal_still_trades(self, world: World, executor: Executor) -> None:
        """The other half of the rule: only management is refused."""
        outcomes = await executor.execute_signal((await world.signal()).id)
        assert len(outcomes) == 1
        assert outcomes[0].opened


class TestTellingTheOwner:
    """What the owner does from the Mini App reaches the chat.

    On the client's demo account, 2026-09-14, 25% and then 50% of a BTC long
    were closed from the positions sheet and its stop was taken to break-even;
    the venue did all three and Telegram heard about none of them.
    """

    async def test_a_partial_close_is_announced_with_what_is_left(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        closer: Closer,
        uow_factory,
    ) -> None:
        trade_id = await open_position(executor, brackets, world)

        result = await closer.close(trade_id, percent=Decimal(50))
        assert result.accepted, result.detail
        await closer.announce(result, reason=ExitReason.MANUAL)

        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            remaining = trade.remaining_qty
            payloads = [
                row.payload
                for row in await uow.outbox.list_all()
                if row.kind is NotificationKind.POSITION_CLOSED
            ]

        assert len(payloads) == 1
        assert payloads[0]["partial"] is True
        assert Decimal(payloads[0]["qty"]) == result.requested_qty
        assert Decimal(payloads[0]["remaining_qty"]) == remaining

    async def test_a_close_that_leaves_nothing_is_not_called_partial(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        closer: Closer,
        uow_factory,
    ) -> None:
        """Its fill closes the trade, and that message says how it ended."""
        trade_id = await open_position(executor, brackets, world)

        result = await closer.close(trade_id)
        assert result.accepted, result.detail
        await closer.announce(result, reason=ExitReason.MANUAL)

        async with uow_factory.read_only() as uow:
            partials = [
                row
                for row in await uow.outbox.list_all()
                if row.kind is NotificationKind.POSITION_CLOSED and row.payload.get("partial")
            ]
        assert partials == []

    async def test_a_stop_taken_to_break_even_is_announced(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        closer: Closer,
        market,
        uow_factory,
    ) -> None:
        trade_id = await open_position(executor, brackets, world)
        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None and trade.avg_entry_price is not None
            entry, previous = trade.avg_entry_price, trade.sl_price
        # A long's stop at the entry is only a stop while the market is above it.
        market.prices[SYMBOL] = entry + Decimal(1)

        change = await closer.move_stop(trade_id, entry)
        assert change.applied, change.detail
        await closer.announce_stop(change, break_even=True)

        async with uow_factory.read_only() as uow:
            payloads = [
                row.payload
                for row in await uow.outbox.list_all()
                if row.kind is NotificationKind.TRAILING_MOVED
            ]
        assert len(payloads) == 1
        assert payloads[0]["manual"] is True
        assert payloads[0]["break_even"] is True
        assert Decimal(payloads[0]["to"]) == entry
        assert Decimal(payloads[0]["from"]) == previous


class TestClosing:
    async def test_a_full_close_flattens_and_retires_the_protection(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        closer: Closer,
        adapter,
        uow_factory,
    ) -> None:
        trade_id = await open_position(executor, brackets, world)
        result = await closer.close(trade_id)

        assert result.accepted, result.detail
        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            status, remaining, reason = trade.status, trade.remaining_qty, trade.exit_reason

        assert status is TradeStatus.CLOSED
        assert remaining == Decimal(0)
        assert reason is ExitReason.MANUAL
        assert not await adapter.fetch_positions()
        assert not await adapter.fetch_open_orders(SYMBOL)

    async def test_a_partial_close_resizes_what_is_left(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        closer: Closer,
        uow_factory,
    ) -> None:
        """The remaining stop must cover what is left and no more."""
        trade_id = await open_position(executor, brackets, world)
        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            opened_qty = trade.filled_qty

        result = await closer.close(trade_id, percent=Decimal(50))
        assert result.accepted, result.detail

        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            status, remaining = trade.status, trade.remaining_qty
            stops = [
                order.amount
                for order in await uow.orders.for_trade(trade_id)
                if order.purpose is OrderPurpose.SL
                and order.status in (OrderStatus.SUBMITTED, OrderStatus.OPEN)
            ]

        assert status is TradeStatus.SCALING_OUT
        assert remaining < opened_qty
        assert stops == [remaining]

    async def test_a_percentage_is_of_what_is_left_not_of_the_original(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        closer: Closer,
        uow_factory,
    ) -> None:
        """ "Close half" said twice closes half, then half of the half. That is
        what the words mean and what a second tap on a phone should do."""
        trade_id = await open_position(executor, brackets, world)
        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            original = trade.filled_qty

        first = await closer.close(trade_id, percent=Decimal(50))
        second = await closer.close(trade_id, percent=Decimal(50))

        assert first.accepted and second.accepted
        assert second.requested_qty < first.requested_qty
        assert first.requested_qty + second.requested_qty < original

    async def test_closing_a_flat_position_says_so_rather_than_ordering(
        self, world: World, executor: Executor, brackets: BracketManager, closer: Closer
    ) -> None:
        trade_id = await open_position(executor, brackets, world)
        await closer.close(trade_id)
        again = await closer.close(trade_id)
        assert not again.accepted
        assert "already flat" in again.detail


class TestStopEdits:
    async def test_the_owner_may_move_the_stop_and_the_bracket_follows(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        closer: Closer,
        uow_factory,
    ) -> None:
        trade_id = await open_position(executor, brackets, world)
        change = await closer.move_stop(trade_id, Decimal(71_000))

        assert change.applied
        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            stop = trade.sl_price
            live_stops = [
                order.trigger_price
                for order in await uow.orders.for_trade(trade_id)
                if order.purpose is OrderPurpose.SL
                and order.status in (OrderStatus.SUBMITTED, OrderStatus.OPEN)
            ]
        assert stop == Decimal(71_000)
        assert live_stops == [Decimal(71_000)]

    async def test_the_owner_may_widen_a_stop_even_though_a_rule_may_not(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        closer: Closer,
        uow_factory,
    ) -> None:
        """The stop-only-moves-toward-profit invariant governs rules the machine
        applies on its own. A person looking at a chart may decide otherwise,
        and refusing them only means they do it in the venue's app where this
        system cannot see it. It is audited either way."""
        trade_id = await open_position(executor, brackets, world)
        change = await closer.move_stop(trade_id, Decimal(69_000), actor=AuditActor.OWNER)

        assert change.applied
        async with uow_factory.read_only() as uow:
            entries = await uow.audit.for_entity(entity_type="trade", entity_id=trade_id)
            actions = [entry.action for entry in entries]
        assert "trade.stop_moved" in actions

    async def test_break_even_is_allowed_once_the_position_is_in_profit(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        closer: Closer,
        market,
        uow_factory,
    ) -> None:
        """The one move the break-even button exists for.

        The check compared against the average entry with ``>=``, so a stop *at*
        the entry was "on the wrong side of" itself and break-even was refused on
        every position -- found on the client's demo account, 2026-09-13, on a
        BTC long that was in profit.
        """
        trade_id = await open_position(executor, brackets, world)
        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None and trade.avg_entry_price is not None
            entry = trade.avg_entry_price
        market.prices[SYMBOL] = entry + Decimal(500)

        change = await closer.move_stop(trade_id, entry)

        assert change.applied, change.detail
        assert change.new_stop == entry

    async def test_break_even_is_refused_while_the_position_is_under_water(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        closer: Closer,
        market,
        uow_factory,
    ) -> None:
        """A long stop above the market is an order to close now, not a stop."""
        trade_id = await open_position(executor, brackets, world)
        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None and trade.avg_entry_price is not None
            entry = trade.avg_entry_price
        market.prices[SYMBOL] = entry - Decimal(500)

        change = await closer.move_stop(trade_id, entry)

        assert not change.applied
        assert "would fire immediately" in change.detail

    async def test_a_stop_on_the_wrong_side_of_the_entry_is_refused(
        self, world: World, executor: Executor, brackets: BracketManager, closer: Closer
    ) -> None:
        """That is not a stop. It is an order to close at a profit, and it would
        fire the instant it was placed."""
        trade_id = await open_position(executor, brackets, world)
        change = await closer.move_stop(trade_id, Decimal(80_000))
        assert not change.applied
        assert "wrong side" in change.detail

    @pytest.mark.parametrize("bad", ["0", "-1"])
    async def test_a_stop_that_is_not_a_price_is_refused(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        closer: Closer,
        bad: str,
    ) -> None:
        trade_id = await open_position(executor, brackets, world)
        change = await closer.move_stop(trade_id, Decimal(bad))
        assert not change.applied


class TestExpiry:
    async def test_an_entry_that_never_filled_is_abandoned_quietly(
        self, world: World, executor: Executor, closer: Closer, adapter, uow_factory
    ) -> None:
        """A crypto venue has no good-till-date, so this has to be swept for.
        What survives a restart is the column, not a timer."""
        world.profile.order_type = EntryOrderType.LIMIT
        world.profile.signal_expiration_minutes = 1
        await world.session.flush()

        # A long whose entry sits well below the market: it rests, unfilled.
        opened = (
            await executor.open_trade(
                (await world.signal(entries=["60000"], stop="55000", tps=["65000"])).id,
                world.route,
            )
        )[0]
        trade_id = opened.trade_id or 0
        assert not await adapter.fetch_positions()

        expired = await closer.expire_stale(now=dt.datetime.now(dt.UTC) + dt.timedelta(hours=2))
        assert expired == [trade_id]

        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            status, reason = trade.status, trade.exit_reason
            claimed = await uow.outbox.claim_due(limit=50)
            queued = [item.kind.value for item in claimed]
            withdrawn = [
                item.payload for item in claimed if item.kind is NotificationKind.ENTRY_WITHDRAWN
            ]

        assert status is TradeStatus.EXPIRED
        assert reason is ExitReason.EXPIRED
        assert not await adapter.fetch_open_orders(SYMBOL)
        # Not "position closed": there never was a position. But not silence
        # either -- the chat said "orders registered", and it has to say how
        # that ended.
        assert "position_closed" not in queued
        assert [payload["reason"] for payload in withdrawn] == ["expired"]

    async def test_an_owner_cancel_is_recorded_as_a_cancel_not_an_expiry(
        self, world: World, executor: Executor, closer: Closer, adapter, uow_factory
    ) -> None:
        """Who asked is part of the record.

        Cancelling went through the expiry machinery and came out labelled
        ``expired`` with "expired before it filled" on the order -- so an entry
        the owner cancelled a minute after placing it read as one the bot had let
        run out. Found on the client's demo account, 2026-09-13.
        """
        world.profile.order_type = EntryOrderType.LIMIT
        await world.session.flush()
        opened = (
            await executor.open_trade(
                (await world.signal(entries=["60000"], stop="55000", tps=["65000"])).id,
                world.route,
            )
        )[0]
        trade_id = opened.trade_id or 0

        assert await closer.cancel(trade_id)

        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            status, reason = trade.status, trade.exit_reason
            errors = [
                order.error_message
                for order in await uow.orders.for_trade(trade_id)
                if order.purpose is OrderPurpose.ENTRY
            ]
            actions = [
                entry.action
                for entry in await uow.audit.for_entity(entity_type="trade", entity_id=trade_id)
            ]

        assert status is TradeStatus.CANCELLED
        assert reason is ExitReason.MANUAL
        assert errors == ["cancelled by the owner"]
        assert "trade.entry_cancelled" in actions
        assert not await adapter.fetch_open_orders(SYMBOL)

        # The Mini App's cancel said nothing in Telegram, leaving "orders
        # registered" without an ending. Found on the demo account, 2026-09-14.
        async with uow_factory.read_only() as uow:
            withdrawn = [
                item.payload
                for item in await uow.outbox.claim_due(limit=50)
                if item.kind is NotificationKind.ENTRY_WITHDRAWN
            ]
        assert [payload["reason"] for payload in withdrawn] == ["owner"]

    async def test_a_cancel_that_answers_for_itself_is_not_announced_twice(
        self, world: World, executor: Executor, closer: Closer, uow_factory
    ) -> None:
        """The bot's button replies in place; a notification as well says it twice."""
        world.profile.order_type = EntryOrderType.LIMIT
        await world.session.flush()
        opened = (
            await executor.open_trade(
                (await world.signal(entries=["60000"], stop="55000", tps=["65000"])).id,
                world.route,
            )
        )[0]

        assert await closer.cancel(opened.trade_id or 0, announce=False)

        async with uow_factory.read_only() as uow:
            kinds = [item.kind for item in await uow.outbox.claim_due(limit=50)]
        assert NotificationKind.ENTRY_WITHDRAWN not in kinds

    async def test_a_trade_that_is_not_yet_due_is_left_alone(
        self, world: World, executor: Executor, closer: Closer
    ) -> None:
        world.profile.order_type = EntryOrderType.LIMIT
        world.profile.signal_expiration_minutes = 60
        await world.session.flush()

        await executor.open_trade(
            (await world.signal(entries=["60000"], stop="55000", tps=["65000"])).id,
            world.route,
        )
        assert await closer.expire_stale() == []

    async def test_limit_then_market_takes_the_trade_at_the_deadline(
        self, world: World, executor: Executor, closer: Closer, adapter, uow_factory
    ) -> None:
        """The owner wanted this trade more than they wanted the price."""
        world.profile.order_type = EntryOrderType.LIMIT_THEN_MARKET
        world.profile.signal_expiration_minutes = 1
        await world.session.flush()

        opened = (
            await executor.open_trade(
                (await world.signal(entries=["60000"], stop="55000", tps=["65000"])).id,
                world.route,
            )
        )[0]
        trade_id = opened.trade_id or 0

        await closer.expire_stale(now=dt.datetime.now(dt.UTC) + dt.timedelta(hours=2))

        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            status, filled = trade.status, trade.filled_qty

        assert status is TradeStatus.OPEN
        assert filled > Decimal(0)
        positions = await adapter.fetch_positions()
        assert [position.side for position in positions] == [Side.LONG]

    async def test_an_ambiguous_chase_is_left_for_the_reconciler_not_called_rejected(
        self, world: World, executor: Executor, closer: Closer, adapter, uow_factory
    ) -> None:
        """A timeout on a *market* entry is not a refusal.

        `_chase` caught `AmbiguousResultError` under `ExchangeError` and wrote
        REJECTED -- and REJECTED is not in `UNSETTLED_ORDER_STATUSES`, so the
        reconciler never looks at the order again. The request may well have
        reached the venue and filled, which leaves a live position nothing here
        knows about: no ladder, no stop of ours, no watchdog. UNKNOWN is the
        status that gets it settled by `client_order_id`.
        """
        from src.exchanges.errors import AmbiguousResultError

        world.profile.order_type = EntryOrderType.LIMIT_THEN_MARKET
        world.profile.signal_expiration_minutes = 1
        await world.session.flush()

        opened = (
            await executor.open_trade(
                (await world.signal(entries=["60000"], stop="55000", tps=["65000"])).id,
                world.route,
            )
        )[0]
        trade_id = opened.trade_id or 0

        async def times_out(*_args: object, **_kwargs: object) -> object:
            raise AmbiguousResultError("RequestTimeout: the venue never answered")

        adapter.place_entry = times_out  # type: ignore[method-assign]

        await closer.expire_stale(now=dt.datetime.now(dt.UTC) + dt.timedelta(hours=2))

        async with uow_factory.read_only() as uow:
            chased = [
                order.status
                for order in await uow.orders.for_trade(trade_id)
                if order.purpose is OrderPurpose.ENTRY and order.order_type is OrderType.MARKET
            ]

        assert chased == [OrderStatus.UNKNOWN], (
            "an unanswered market order is in doubt, not refused"
        )
        assert OrderStatus.UNKNOWN in UNSETTLED_ORDER_STATUSES, (
            "and UNKNOWN is what puts it on the reconciler's queue"
        )


class TestExpiryRaces:
    """The failure the live run produced, and the reason expiry now asks first.

    A stop-entry triggered and filled while our row still said resting. The
    cancel was tolerated as "already gone", the trade was marked expired, and a
    real 0.35 BTC position was left with no trade claiming it. The reconciler
    adopted it -- nothing was lost -- but an adopted position is one the
    watchdog will not manage, with no ladder and no stop of ours.
    """

    async def test_an_entry_that_filled_first_is_kept_not_expired(
        self,
        world: World,
        executor: Executor,
        closer: Closer,
        adapter,
        market,
        uow_factory,
    ) -> None:
        world.profile.order_type = EntryOrderType.LIMIT
        world.profile.signal_expiration_minutes = 1
        await world.session.flush()

        opened = (
            await executor.open_trade(
                (await world.signal(entries=["60000"], stop="55000", tps=["65000"])).id,
                world.route,
            )
        )[0]
        trade_id = opened.trade_id or 0

        # The market reaches the entry and the venue fills it -- and nothing has
        # told our rows about it yet, which is exactly the live sequence.
        market.prices[SYMBOL] = Decimal(59_000)
        await adapter.poll(SYMBOL)
        assert await adapter.fetch_positions()

        expired = await closer.expire_stale(now=dt.datetime.now(dt.UTC) + dt.timedelta(hours=2))

        assert expired == [], "a filled entry is a position, not an expiry"
        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            status, filled = trade.status, trade.filled_qty
        assert status is TradeStatus.OPEN
        assert filled > Decimal(0)

    async def test_the_position_it_kept_is_protected(
        self,
        world: World,
        executor: Executor,
        closer: Closer,
        adapter,
        market,
        uow_factory,
    ) -> None:
        """Spared is not enough -- it has to be managed."""
        world.profile.order_type = EntryOrderType.LIMIT
        world.profile.signal_expiration_minutes = 1
        await world.session.flush()

        opened = (
            await executor.open_trade(
                (await world.signal(entries=["60000"], stop="55000", tps=["65000"])).id,
                world.route,
            )
        )[0]
        trade_id = opened.trade_id or 0
        market.prices[SYMBOL] = Decimal(59_000)
        await adapter.poll(SYMBOL)

        await closer.expire_stale(now=dt.datetime.now(dt.UTC) + dt.timedelta(hours=2))

        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            confirmed, remaining = trade.sl_confirmed, trade.remaining_qty
            protective = [
                order.purpose
                for order in await uow.orders.for_trade(trade_id)
                if order.purpose in (OrderPurpose.SL, OrderPurpose.TP)
                and order.status in (OrderStatus.SUBMITTED, OrderStatus.OPEN)
            ]
        assert confirmed
        assert remaining > Decimal(0)
        assert OrderPurpose.SL in protective, "the bracket converged for the kept position"
