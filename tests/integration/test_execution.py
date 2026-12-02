"""The execution path, end to end, against a real database and a real adapter.

Nothing here is mocked out of the way. The rows go into PostgreSQL and are read
back with the same constraints production has; the orders go to the paper
adapter, which is a full implementation of the port and really matches, really
rounds to the venue's tick and step, and really refuses an order it cannot
fill. What is *not* real is the money and the network -- which is exactly the
part these tests do not need.

The questions being asked are the ones that decide whether this system can be
trusted with a position:

* does a row exist before the order does, and does it carry the id the venue
  was given?
* does a position ever exist without a stop?
* does a denial leave a record an owner can read?
* does the same signal arriving twice produce one trade?
* does the ladder follow what actually filled rather than what was planned?
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest
from sqlalchemy import text

from src.db.uow import UnitOfWorkFactory
from src.domain.enums import (
    EntryOrderType,
    LegKind,
    LeverageMode,
    OrderPurpose,
    OrderStatus,
    Side,
    TradeStatus,
)
from src.trading.bracket import BracketManager
from src.trading.executor import Executor
from tests.support.world import SYMBOL, World

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


# ---------------------------------------------------------------------------
# Opening a position
# ---------------------------------------------------------------------------


class TestOpening:
    async def test_a_market_entry_opens_a_protected_position(
        self, world: World, executor: Executor, uow_factory: UnitOfWorkFactory
    ) -> None:
        signal = await world.signal()
        outcome = (await executor.open_trade(signal.id, world.route))[0]

        assert outcome.opened, outcome.detail
        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(outcome.trade_id or 0)
            assert trade is not None
            assert trade.status is TradeStatus.OPEN
            assert trade.filled_qty > Decimal(0)
            assert trade.avg_entry_price is not None
            # The stop rode on the entry, so there was never an instant at which
            # this position existed without one.
            assert trade.sl_confirmed is True
            assert trade.sl_price == trade.initial_sl_price

    async def test_the_row_exists_before_the_order_and_carries_its_id(
        self, world: World, executor: Executor, uow_factory: UnitOfWorkFactory, adapter
    ) -> None:
        """The rule the whole module is built around.

        The client order id is minted and committed first, so the venue and the
        database agree about what to call the order before it is sent -- which
        is what makes an ambiguous timeout a question we can still ask.
        """
        signal = await world.signal()
        outcome = (await executor.open_trade(signal.id, world.route))[0]

        async with uow_factory.read_only() as uow:
            orders = await uow.orders.for_trade(outcome.trade_id or 0)
            entries = [order for order in orders if order.purpose is OrderPurpose.ENTRY]
            assert len(entries) == 1
            assert entries[0].client_order_id.startswith("sst-")
            assert entries[0].status is OrderStatus.FILLED
            client_order_id = entries[0].client_order_id

        on_venue = await adapter.fetch_order(SYMBOL, client_order_id=client_order_id)
        assert on_venue.client_order_id == client_order_id

    async def test_the_planned_numbers_are_written_down(
        self, world: World, executor: Executor, uow_factory: UnitOfWorkFactory
    ) -> None:
        """A trade nobody can explain afterwards is a trade nobody can audit."""
        signal = await world.signal()
        outcome = (await executor.open_trade(signal.id, world.route))[0]

        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(outcome.trade_id or 0)
            assert trade is not None
            assert trade.planned_qty > Decimal(0)
            assert trade.planned_risk_usd > Decimal(0)
            snapshot = trade.risk_profile_snapshot
            assert snapshot["profile"]["name"] == "default"
            assert snapshot["profile"]["leverage_mode"] == "from_signal_capped"
            assert snapshot["profile"]["leverage"] == 5
            assert snapshot["profile"]["max_leverage"] == 20
            assert snapshot["plan"]["stop_price"] == "70000"
            assert snapshot["market"]["mark_price"] == "72000"

    @pytest.mark.parametrize(
        ("signal_leverage", "expected"),
        [(8, 8), (50, 10), (None, 3)],
        ids=["signal-below-cap", "signal-above-cap", "signal-omits-leverage"],
    )
    async def test_the_saved_leverage_policy_reaches_the_venue(
        self,
        signal_leverage: int | None,
        expected: int,
        world: World,
        executor: Executor,
        uow_factory: UnitOfWorkFactory,
        adapter,
    ) -> None:
        """The full settings chain, not merely the pure resolver.

        With a 3x fallback and a 10x ceiling: an explicit 8x stays 8x, 50x is
        capped at 10x, and only a signal that truly names no leverage uses 3x.
        The final assertion reads the simulator's venue position, proving that
        the database setting travelled through the plan and ``set_leverage``.
        """
        world.profile.leverage_mode = LeverageMode.FROM_SIGNAL_CAPPED
        world.profile.leverage = 3
        world.profile.max_leverage = 10
        await world.session.flush()
        signal = await world.signal()
        signal.leverage_hint = signal_leverage
        await world.session.flush()

        outcome = (await executor.open_trade(signal.id, world.route))[0]

        assert outcome.opened, outcome.detail
        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(outcome.trade_id or 0)
            assert trade is not None
            assert trade.leverage == expected
            assert trade.risk_profile_snapshot["plan"]["leverage"] == expected
        positions = await adapter.fetch_positions()
        assert positions[0].leverage == expected

    async def test_the_legs_are_rows_before_anything_is_placed(
        self, world: World, executor: Executor, uow_factory: UnitOfWorkFactory
    ) -> None:
        signal = await world.signal()
        outcome = (await executor.open_trade(signal.id, world.route))[0]

        async with uow_factory.read_only() as uow:
            legs = await uow.trades.legs(outcome.trade_id or 0)
            kinds = [(leg.kind, leg.leg_index) for leg in legs]
        assert (LegKind.SL, 1) in kinds
        assert [(LegKind.TP, i) for i in (1, 2, 3)] == sorted(
            k for k in kinds if k[0] is LegKind.TP
        )

    async def test_a_short_sells_to_open(
        self, world: World, executor: Executor, uow_factory: UnitOfWorkFactory, adapter
    ) -> None:
        signal = await world.signal(side=Side.SHORT, stop="74000", tps=["70000", "68000", "66000"])
        outcome = (await executor.open_trade(signal.id, world.route))[0]
        assert outcome.opened, outcome.detail

        positions = await adapter.fetch_positions()
        assert [position.side for position in positions] == [Side.SHORT]


class TestIdempotence:
    async def test_the_same_signal_twice_is_one_trade(
        self, world: World, executor: Executor, uow_factory: UnitOfWorkFactory
    ) -> None:
        """Telegram redelivers, and so does a restart. One signal, one trade.

        Asked before the insert so the answer is a clean "already acted on"
        rather than an ``IntegrityError`` from the unique constraint -- which is
        still there underneath, and is what makes this true across processes.
        """
        signal = await world.signal()
        first = (await executor.open_trade(signal.id, world.route))[0]
        second = (await executor.open_trade(signal.id, world.route))[0]

        assert second.trade_id == first.trade_id
        assert "already been acted on" in second.detail
        async with uow_factory.read_only() as uow:
            assert await uow.trades.count() == 1


class TestDenials:
    async def test_a_denied_signal_is_a_row_with_a_reason(
        self, world: World, executor: Executor, uow_factory: UnitOfWorkFactory
    ) -> None:
        """ "Why did it not trade that one" is the question owners ask most, and
        the reference projects could only answer it from stdout."""
        world.profile.block_symbols = [SYMBOL]
        await world.session.flush()

        signal = await world.signal()
        outcome = (await executor.open_trade(signal.id, world.route))[0]

        assert outcome.status is TradeStatus.DENIED
        assert outcome.denial is not None
        assert outcome.denial.code.value == "symbol_blocked"
        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(outcome.trade_id or 0)
            assert trade is not None
            assert trade.deny_reason == "symbol_blocked"
            assert trade.deny_details["symbol"] == SYMBOL

    async def test_an_unlisted_symbol_is_denied_not_raised(
        self, world: World, executor: Executor
    ) -> None:
        """It cannot wait for the gates -- every gate after ``symbol_known``
        needs a spec that does not exist -- so it is taken early and recorded
        the same way, and the owner sees one kind of row rather than two."""
        signal = await world.signal(symbol="NOTACOIN/USDT:USDT")
        outcome = (await executor.open_trade(signal.id, world.route))[0]
        assert outcome.status is TradeStatus.DENIED
        assert outcome.denial is not None
        assert outcome.denial.code.value == "unknown_symbol"

    async def test_a_denial_does_not_reach_the_venue(
        self, world: World, executor: Executor, adapter
    ) -> None:
        world.profile.block_symbols = [SYMBOL]
        await world.session.flush()

        await executor.open_trade((await world.signal()).id, world.route)
        assert not await adapter.fetch_positions()
        assert not await adapter.fetch_open_orders()

    async def test_the_slot_can_only_be_held_once(self, world: World, executor: Executor) -> None:
        """Two signals for the same symbol and side on one account.

        The second is refused by name. Underneath, the partial unique index
        makes it impossible even without the check -- the reference does a
        read-then-write with no lock and loses that race.
        """
        first = (await executor.open_trade((await world.signal()).id, world.route))[0]
        assert first.opened

        second = (await executor.open_trade((await world.signal()).id, world.route))[0]
        assert second.status is TradeStatus.DENIED
        assert second.denial is not None
        assert second.denial.code.value == "position_already_open"


# ---------------------------------------------------------------------------
# Protection
# ---------------------------------------------------------------------------


class TestBracket:
    async def test_the_ladder_is_placed_from_what_actually_filled(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        uow_factory: UnitOfWorkFactory,
    ) -> None:
        outcome = (await executor.open_trade((await world.signal()).id, world.route))[0]
        report = await brackets.sync(outcome.trade_id or 0)

        assert report.protected, report.notes
        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(outcome.trade_id or 0)
            orders = await uow.orders.for_trade(outcome.trade_id or 0)
            assert trade is not None

            targets = [order for order in orders if order.purpose is OrderPurpose.TP]
            stops = [order for order in orders if order.purpose is OrderPurpose.SL]
            assert len(targets) == 3
            assert len(stops) == 1
            # The rungs close the position exactly: no dust left behind that
            # the position could never trade out of.
            assert sum((order.amount for order in targets), Decimal(0)) == trade.filled_qty
            assert stops[0].amount == trade.filled_qty
            assert all(order.reduce_only for order in [*targets, *stops])

    async def test_syncing_twice_places_nothing_the_second_time(
        self, world: World, executor: Executor, brackets: BracketManager
    ) -> None:
        """It is called from four places and two of them will sometimes fire at
        once, so idempotence is a requirement rather than a nicety."""
        outcome = (await executor.open_trade((await world.signal()).id, world.route))[0]
        first = await brackets.sync(outcome.trade_id or 0)
        second = await brackets.sync(outcome.trade_id or 0)

        assert first.changed
        assert not second.changed
        assert len(second.already_correct) == len(first.placed)

    async def test_the_stop_is_on_the_venue_and_ours_by_id(
        self, world: World, executor: Executor, brackets: BracketManager, adapter
    ) -> None:
        outcome = (await executor.open_trade((await world.signal()).id, world.route))[0]
        await brackets.sync(outcome.trade_id or 0)

        open_orders = await adapter.fetch_open_orders(SYMBOL)
        ours = [order for order in open_orders if (order.client_order_id or "").startswith("sst-")]
        assert len(ours) == len(open_orders)
        assert any("-sl-" in (order.client_order_id or "") for order in ours)

    async def test_a_flat_position_has_its_protection_taken_off(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        adapter,
        uow_factory: UnitOfWorkFactory,
    ) -> None:
        outcome = (await executor.open_trade((await world.signal()).id, world.route))[0]
        trade_id = outcome.trade_id or 0
        await brackets.sync(trade_id)

        async with uow_factory() as uow:
            trade = await uow.trades.get(trade_id)
            assert trade is not None
            trade.closed_qty = trade.filled_qty

        report = await brackets.sync(trade_id)
        assert "flat" in " ".join(report.notes)
        assert not await adapter.fetch_open_orders(SYMBOL)


class TestSilentAcknowledgement:
    """What a real venue did, and what it cost.

    BingX answers ``createOrder`` for a market order without a fill quantity or
    an average price. The position exists the instant the response is written,
    but the acknowledgement says nothing about it -- so the trade sat at
    ``opening`` with ``filled_qty`` zero, and the bracket manager, reading those
    rows, correctly concluded there was nothing to protect and placed no ladder.
    The stop rode in on the entry so the position was safe throughout; the
    take-profits simply were not there until the reconciler noticed.
    """

    async def test_an_ack_with_no_fill_is_verified_against_the_venue(
        self, world: World, executor: Executor, adapter, uow_factory: UnitOfWorkFactory
    ) -> None:
        original = adapter.place_entry

        async def silent(request):
            ack = await original(request)
            # The venue filled it and told us nothing, exactly as BingX does.
            return replace(ack, filled=Decimal(0), average=None, status=OrderStatus.OPEN)

        adapter.place_entry = silent
        outcome = (await executor.open_trade((await world.signal()).id, world.route))[0]

        async with uow_factory.read_only() as uow:
            trade = await uow.trades.get(outcome.trade_id or 0)
            assert trade is not None
            status, filled, average = trade.status, trade.filled_qty, trade.avg_entry_price

        assert status is TradeStatus.OPEN, "the verification read has to find the fill"
        assert filled > Decimal(0)
        assert average is not None

    async def test_the_ladder_is_placed_after_a_silent_ack(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        adapter,
        uow_factory: UnitOfWorkFactory,
    ) -> None:
        """The consequence, and the thing that was actually missing."""
        original = adapter.place_entry

        async def silent(request):
            ack = await original(request)
            return replace(ack, filled=Decimal(0), average=None, status=OrderStatus.OPEN)

        adapter.place_entry = silent
        outcome = (await executor.open_trade((await world.signal()).id, world.route))[0]
        report = await brackets.sync(outcome.trade_id or 0)

        assert report.protected
        assert len(report.placed) == 4, "one stop and three targets"


class TestRetirementNeverCancelsAnEntry:
    """The other thing running against BingX caught.

    The flat-position sweep matched the live *entry* order by trade id and tried
    to cancel it. Harmless there only because that order had already filled -- on
    a laddered entry it would have cancelled a leg the trade was still waiting
    for. Cancelling an unfilled entry is the expiry sweep's decision, taken
    against a deadline; this one is taken because a position is flat, and a
    trade whose entry has not filled is also flat.
    """

    async def test_a_resting_entry_survives_a_flat_position_sweep(
        self,
        world: World,
        executor: Executor,
        brackets: BracketManager,
        adapter,
        uow_factory: UnitOfWorkFactory,
    ) -> None:
        world.profile.order_type = EntryOrderType.LIMIT
        await world.session.flush()

        # A long whose entry rests well below the market: nothing fills, so the
        # trade is flat and the sweep runs.
        opened = (
            await executor.open_trade(
                (await world.signal(entries=["60000"], stop="55000", tps=["65000"])).id,
                world.route,
            )
        )[0]
        trade_id = opened.trade_id or 0

        report = await brackets.sync(trade_id)
        assert "flat" in " ".join(report.notes)

        async with uow_factory.read_only() as uow:
            entries = [
                order.status
                for order in await uow.orders.for_trade(trade_id)
                if order.purpose is OrderPurpose.ENTRY
            ]
        assert entries == [OrderStatus.SUBMITTED] or entries == [OrderStatus.OPEN]
        resting = await adapter.fetch_open_orders(SYMBOL)
        assert len(resting) == 1, "the entry is still on the venue"


class TestTheReasonReachesTheDatabase:
    """A signal that routes nowhere has to say so on the screen, not in a log.

    The signals tab draws its per-account outcomes off trade rows, so a signal
    that never became a trade has nothing to draw -- and falls back to
    `parsed_signal.route_denial_code`, which is the whole point of that column.

    It was written inside `self._uow.read_only()`, whose docstring is "a
    transaction that always rolls back". So the column was set on every refusal
    and committed on none of them, and the owner's card said "not acted on yet"
    for a channel that had been switched off for a week.
    """

    async def test_a_disabled_channel_records_why(self, executor, world, session) -> None:
        signal = await world.signal()
        world.channel.is_enabled = False
        await session.flush()

        outcomes = await executor.execute_signal(int(signal.id))

        assert outcomes == [], "a channel that is off produces no trade"
        await session.refresh(signal)
        assert signal.route_denial_code == "channel_disabled"
        assert signal.route_denial_detail

    async def test_the_reason_is_cleared_once_the_channel_is_fixed(
        self, executor, world, session
    ) -> None:
        """Otherwise the card keeps showing the reason it used to fail for."""
        stale = await world.signal()
        world.channel.is_enabled = False
        await session.flush()
        await executor.execute_signal(int(stale.id))
        await session.refresh(stale)
        assert stale.route_denial_code == "channel_disabled"

        world.channel.is_enabled = True
        await session.flush()
        fixed = await world.signal()
        await executor.execute_signal(int(fixed.id))

        await session.refresh(fixed)
        assert fixed.route_denial_code is None

    async def test_an_account_with_no_adapter_says_so_too(
        self, executor, world, session, pool
    ) -> None:
        """The largest silent class, and the one the client actually hit.

        Routing succeeds, the executor gets as far as the account, and then
        `_skipped` returns an outcome that no trade row backs -- seven such
        paths, plus `SignalNotActionableError`. Because the card reads outcomes
        off trade rows, it had nothing at all to draw and fell back to "not
        acted on yet", about a signal the system had already given up on.

        A gate denial is *not* this case and never was: it writes a trade row
        with a deny reason, and the card shows it. This is the half that
        happens before any row exists -- the account gone, no profile
        resolving, the adapter never started, the venue refusing to answer.
        """
        signal = await world.signal()
        # The adapter pool lost this account: a key that failed at boot, a
        # venue that would not load its markets. `adapters.start` logs it and
        # carries on, which is right -- and left the signal silent.
        pool._adapters.pop(world.account.id, None)

        outcomes = await executor.execute_signal(int(signal.id))

        assert all(outcome.trade_id is None for outcome in outcomes), "no trade row exists"
        await session.refresh(signal)
        assert signal.route_denial_code is not None, "silence is the bug"
        assert signal.route_denial_detail


# ---------------------------------------------------------------------------
# Tiered signals: one trade per entry rung
# ---------------------------------------------------------------------------


class TestTieredSignal:
    """The client's reading of a two-entry signal, implemented 2026-09-29.

    Two entry points are two trades, each with the signal's own stop and
    targets and its allocation share of the risk budget -- not two legs of one
    position. Under ``LADDER`` the executor splits the signal before the
    planner sees it, so every rung walks the full decide-then-place path, and
    the rung number lives on the trade row.
    """

    async def test_a_two_entry_signal_opens_two_trades(
        self, world: World, executor: Executor, uow_factory: UnitOfWorkFactory
    ) -> None:
        from src.domain.enums import EntryMode

        world.profile.entry_mode = EntryMode.LADDER
        world.profile.entry_allocation = [Decimal("66.67"), Decimal("33.33")]
        world.profile.max_entries = 2
        # Resting limits, so the entry order rows carry a written price rather
        # than a breakout trigger.
        world.profile.order_type = EntryOrderType.LIMIT
        await world.session.flush()

        signal = await world.signal(
            entries=["68000", "66000"], stop="65000", tps=["70000", "72000"]
        )
        outcomes = await executor.open_trade(signal.id, world.route)

        assert len(outcomes) == 2, outcomes
        assert all(outcome.opened for outcome in outcomes)
        async with uow_factory.read_only() as uow:
            trades = sorted(await uow.trades.for_signals([signal.id]), key=lambda t: t.entry_seq)
            assert [t.entry_seq for t in trades] == [1, 2]
            # Each rung is its own position with its own entry price, the
            # signal's stop, and the signal's take-profit ladder.
            entry_prices = []
            for trade in trades:
                orders = await uow.orders.for_trade(trade.id)
                entries = [o for o in orders if o.purpose is OrderPurpose.ENTRY]
                assert len(entries) == 1
                entry_prices.append(entries[0].price)
                assert trade.sl_price == Decimal("65000")
                legs = await uow.session.execute(
                    text("select count(*) from position_leg where trade_id = :t and kind = 'tp'"),
                    {"t": trade.id},
                )
                assert legs.scalar_one() == 2
            assert entry_prices == [Decimal("68000"), Decimal("66000")]
            # The risk budget split along the profile's allocation, not doubled.
            assert trades[0].planned_risk_usd is not None
            assert trades[1].planned_risk_usd is not None
            ratio = float(trades[0].planned_risk_usd / trades[1].planned_risk_usd)
            assert ratio == pytest.approx(2.0, rel=0.01)

    async def test_first_only_still_means_one_trade(
        self, world: World, executor: Executor, uow_factory: UnitOfWorkFactory
    ) -> None:
        """``FIRST_ONLY`` says one trade at the best rung, and still does."""
        signal = await world.signal(
            entries=["68000", "66000"], stop="65000", tps=["70000", "72000"]
        )
        outcomes = await executor.open_trade(signal.id, world.route)

        assert len(outcomes) == 1
        async with uow_factory.read_only() as uow:
            assert await uow.trades.count() == 1
            trade = await uow.trades.get(outcomes[0].trade_id or 0)
            assert trade is not None
            assert trade.entry_seq == 1

    async def test_a_redelivered_tiered_signal_is_still_two_trades(
        self, world: World, executor: Executor, uow_factory: UnitOfWorkFactory
    ) -> None:
        """Idempotence, per rung: executing the same signal again adds nothing."""
        from src.domain.enums import EntryMode

        world.profile.entry_mode = EntryMode.LADDER
        world.profile.entry_allocation = [Decimal("66.67"), Decimal("33.33")]
        world.profile.max_entries = 2
        await world.session.flush()

        signal = await world.signal(
            entries=["68000", "66000"], stop="65000", tps=["70000", "72000"]
        )
        first = await executor.open_trade(signal.id, world.route)
        second = await executor.open_trade(signal.id, world.route)

        assert [o.trade_id for o in first] == [o.trade_id for o in second]
        assert all("already been acted on" in o.detail for o in second)
        async with uow_factory.read_only() as uow:
            assert await uow.trades.count() == 2
