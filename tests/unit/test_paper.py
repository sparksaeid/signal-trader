"""The paper simulator.

Paper mode is the project's main de-risking tool, so the simulator's arithmetic
has to be right for the same reason the live adapter's does: a week of paper
trading is only evidence if the numbers mean something.

Most tests run with slippage and fees switched off, so an assertion is about the
one behaviour it names. Fees and slippage get their own tests, where the exact
figures are checked.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from src.domain.enums import (
    OrderPurpose,
    OrderSide,
    OrderStatus,
    OrderType,
    PositionMode,
    Side,
)
from src.exchanges.errors import InsufficientFundsError, InvalidOrderError, OrderNotFoundError
from src.exchanges.models import SymbolSpec
from src.exchanges.paper import (
    PaperConfig,
    PaperExchangeAdapter,
    StaticMarketData,
)
from src.exchanges.port import (
    AmendStopRequest,
    BracketRequest,
    EntryRequest,
    ProtectiveRequest,
    StopSpec,
)

pytestmark = pytest.mark.unit

SYMBOL = "BTC/USDT:USDT"

#: The real BingX BTC rules, so paper and live round identically.
BTC = SymbolSpec(
    symbol=SYMBOL,
    exchange_symbol="BTC-USDT",
    base="BTC",
    quote="USDT",
    settle="USDT",
    tick_size=Decimal("0.1"),
    step_size=Decimal("0.0001"),
    min_qty=Decimal("0.0001"),
    min_notional=Decimal("2"),
    max_leverage=125,
)


def paper(
    price: Decimal = Decimal("72000"), **overrides: object
) -> tuple[PaperExchangeAdapter, StaticMarketData]:
    """An adapter with frictionless defaults, so a test asserts one thing."""
    data = StaticMarketData({SYMBOL: BTC}, {SYMBOL: price})
    settings: dict[str, object] = {
        "account_id": 1,
        "starting_balance": Decimal(10_000),
        "taker_fee_bps": Decimal(0),
        "maker_fee_bps": Decimal(0),
        "slippage_bps": Decimal(0),
        "default_leverage": 5,
    }
    settings.update(overrides)
    return PaperExchangeAdapter(PaperConfig(**settings), data), data  # type: ignore[arg-type]


def entry(**overrides: object) -> EntryRequest:
    kwargs: dict[str, object] = {
        "symbol": SYMBOL,
        "side": OrderSide.BUY,
        "amount": Decimal("0.01"),
        "client_order_id": "sst-1-entry-0-aaaa1111",
    }
    kwargs.update(overrides)
    return EntryRequest(**kwargs)  # type: ignore[arg-type]


def protective(**overrides: object) -> ProtectiveRequest:
    kwargs: dict[str, object] = {
        "symbol": SYMBOL,
        "side": OrderSide.SELL,
        "amount": Decimal("0.01"),
        "client_order_id": "sst-1-sl-0-cccc3333",
        "purpose": OrderPurpose.SL,
        "trigger_price": Decimal("70000"),
    }
    kwargs.update(overrides)
    return ProtectiveRequest(**kwargs)  # type: ignore[arg-type]


# ==========================================================================
# Opening and closing
# ==========================================================================


async def test_a_market_entry_fills_at_once_and_opens_a_position() -> None:
    adapter, _ = paper()

    ack = await adapter.place_entry(entry())

    assert ack.status is OrderStatus.FILLED
    assert ack.average == Decimal("72000")

    positions = await adapter.fetch_positions()
    assert len(positions) == 1
    assert positions[0].side is Side.LONG
    assert positions[0].contracts == Decimal("0.01")
    assert positions[0].entry_price == Decimal("72000")


async def test_a_limit_entry_rests_until_the_price_reaches_it() -> None:
    adapter, data = paper()

    ack = await adapter.place_entry(entry(order_type=OrderType.LIMIT, price=Decimal("71000")))
    assert ack.status is OrderStatus.OPEN
    assert await adapter.fetch_positions() == ()

    data.prices[SYMBOL] = Decimal("71500")
    await adapter.poll()
    assert await adapter.fetch_positions() == (), "not there yet"

    data.prices[SYMBOL] = Decimal("70900")
    await adapter.poll()
    positions = await adapter.fetch_positions()
    assert len(positions) == 1
    assert positions[0].entry_price == Decimal("71000"), "a limit fills at its own price"


async def test_two_entries_average_into_one_position() -> None:
    """Sized once for the whole position; the average is what the stop measures from."""
    adapter, data = paper()

    await adapter.place_entry(entry())
    data.prices[SYMBOL] = Decimal("73000")
    await adapter.place_entry(entry(client_order_id="sst-1-entry-1-bbbb2222"))

    positions = await adapter.fetch_positions()
    assert positions[0].contracts == Decimal("0.02")
    assert positions[0].entry_price == Decimal("72500")


async def test_closing_a_position_realises_its_profit_into_the_balance() -> None:
    adapter, data = paper()
    await adapter.place_entry(entry())

    data.prices[SYMBOL] = Decimal("73000")
    await adapter.close_position(SYMBOL, Side.LONG, client_order_id="sst-1-close-0-dddd4444")

    balance = await adapter.fetch_balance()
    assert balance.total == Decimal("10010"), "0.01 BTC x 1000 USDT"
    assert await adapter.fetch_positions() == ()


async def test_a_short_makes_money_when_the_price_falls() -> None:
    adapter, data = paper()
    await adapter.place_entry(entry(side=OrderSide.SELL))

    data.prices[SYMBOL] = Decimal("71000")
    await adapter.close_position(SYMBOL, Side.SHORT, client_order_id="sst-1-close-0-dddd4444")

    balance = await adapter.fetch_balance()
    assert balance.total == Decimal("10010")


async def test_closing_a_position_that_does_not_exist_is_an_error() -> None:
    adapter, _ = paper()

    with pytest.raises(OrderNotFoundError):
        await adapter.close_position(SYMBOL, Side.LONG, client_order_id="sst-1-close-0-dddd4444")


# ==========================================================================
# Protection
# ==========================================================================


async def test_an_attached_stop_becomes_a_real_order_when_the_entry_fills() -> None:
    """Which is what a venue does: protection exists once there is a position."""
    adapter, _ = paper()

    ack = await adapter.place_entry(entry(stop_loss=StopSpec(trigger_price=Decimal("70000"))))
    assert ack.stop_attached

    resting = await adapter.fetch_open_orders(SYMBOL)
    assert len(resting) == 1
    assert resting[0].trigger_price == Decimal("70000")
    assert resting[0].reduce_only
    assert resting[0].side is OrderSide.SELL, "closing a long is a sell"


async def test_the_attached_stop_closes_the_position_when_it_is_hit() -> None:
    adapter, data = paper()
    await adapter.place_entry(entry(stop_loss=StopSpec(trigger_price=Decimal("70000"))))

    data.prices[SYMBOL] = Decimal("69500")
    await adapter.poll()

    assert await adapter.fetch_positions() == ()
    balance = await adapter.fetch_balance()
    assert balance.total == Decimal("9980"), "0.01 BTC x 2000 USDT lost, at the trigger"


async def test_a_trigger_direction_is_fixed_when_the_order_is_placed() -> None:
    """Re-deriving it later would fire a stop the instant it was placed.

    The stop below the market must wait for a fall, not fire because the price
    happens to be above it right now.
    """
    adapter, _ = paper()
    await adapter.place_entry(entry(stop_loss=StopSpec(trigger_price=Decimal("70000"))))

    await adapter.poll()

    assert len(await adapter.fetch_positions()) == 1, "the stop must not have fired"


async def test_an_oversized_take_profit_closes_the_position_it_does_not_flip_it() -> None:
    adapter, data = paper()
    await adapter.place_entry(entry(amount=Decimal("0.01")))
    await adapter.place_protective(
        protective(
            purpose=OrderPurpose.TP,
            amount=Decimal("0.05"),  # five times the position
            trigger_price=Decimal("73000"),
            client_order_id="sst-1-tp-0-eeee5555",
        )
    )

    data.prices[SYMBOL] = Decimal("73500")
    await adapter.poll()

    assert await adapter.fetch_positions() == (), "flat, not short"
    fills = await adapter.fetch_my_trades(SYMBOL)
    assert fills[-1].amount == Decimal("0.01")


async def test_a_tick_is_one_price_so_it_can_only_cross_one_side() -> None:
    """A documented limit of the simulator, pinned so it is not mistaken for a bug.

    A real bar that wicked down through the stop and up through the target would
    hit one of them live. Here only the side the observed price lands on can
    trigger, which flatters a volatile market. Fixing it means driving the
    simulation from OHLCV instead of a scalar -- see the module docstring.
    """
    adapter, data = paper()
    await adapter.place_entry(entry())
    await adapter.place_bracket(
        BracketRequest(
            symbol=SYMBOL,
            legs=(
                protective(
                    purpose=OrderPurpose.TP,
                    trigger_price=Decimal("73000"),
                    client_order_id="sst-1-tp-0-eeee5555",
                ),
                protective(trigger_price=Decimal("71000")),
            ),
        )
    )

    data.prices[SYMBOL] = Decimal("71000")
    await adapter.poll()

    balance = await adapter.fetch_balance()
    assert balance.total == Decimal("9990"), "only the stop was crossed"


async def test_several_legs_crossing_in_one_tick_resolve_in_ladder_order() -> None:
    """The ordering the simulator does control.

    Both rungs below sit above the market, so a single jump crosses both. They
    fill nearest-first, and a stop sharing that direction would sort ahead of
    both -- the pessimistic order, for when candles replace scalar ticks.
    """
    adapter, data = paper()
    await adapter.place_entry(entry(amount=Decimal("0.02")))
    await adapter.place_bracket(
        BracketRequest(
            symbol=SYMBOL,
            legs=(
                protective(
                    purpose=OrderPurpose.TP,
                    amount=Decimal("0.01"),
                    trigger_price=Decimal("73000"),
                    client_order_id="sst-1-tp-0-eeee5555",
                ),
                protective(
                    purpose=OrderPurpose.TP,
                    amount=Decimal("0.01"),
                    trigger_price=Decimal("74000"),
                    client_order_id="sst-1-tp-1-ffff6666",
                ),
            ),
        )
    )

    data.prices[SYMBOL] = Decimal("75000")
    await adapter.poll()

    fills = await adapter.fetch_my_trades(SYMBOL)
    assert [fill.price for fill in fills[1:]] == [Decimal("73000"), Decimal("74000")]
    assert await adapter.fetch_positions() == ()


async def test_the_remaining_legs_are_retired_the_moment_the_position_is_flat() -> None:
    """A resting target would otherwise fire against the *next* trade."""
    adapter, data = paper()
    await adapter.place_entry(entry())
    await adapter.place_bracket(
        BracketRequest(
            symbol=SYMBOL,
            legs=(
                protective(
                    purpose=OrderPurpose.TP,
                    trigger_price=Decimal("73000"),
                    client_order_id="sst-1-tp-0-eeee5555",
                ),
                protective(trigger_price=Decimal("70000")),
            ),
        )
    )

    data.prices[SYMBOL] = Decimal("69500")
    await adapter.poll()

    assert await adapter.fetch_open_orders(SYMBOL) == ()
    target = await adapter.fetch_order(SYMBOL, client_order_id="sst-1-tp-0-eeee5555")
    assert target.status is OrderStatus.CANCELLED


async def test_a_bracket_places_its_stop_first() -> None:
    adapter, _ = paper()
    await adapter.place_entry(entry())

    ack = await adapter.place_bracket(
        BracketRequest(
            symbol=SYMBOL,
            legs=(
                protective(
                    purpose=OrderPurpose.TP,
                    trigger_price=Decimal("73000"),
                    client_order_id="sst-1-tp-0-eeee5555",
                ),
                protective(trigger_price=Decimal("70000")),
            ),
        )
    )

    assert ack.complete
    assert ack.stop_is_live
    assert ack.placed[0].purpose is OrderPurpose.SL


async def test_moving_a_stop_places_the_replacement_before_retiring_the_old_one() -> None:
    adapter, _ = paper()
    await adapter.place_entry(entry())
    first = await adapter.place_protective(protective(trigger_price=Decimal("70000")))

    await adapter.amend_stop(
        AmendStopRequest(
            replacement=protective(
                trigger_price=Decimal("71500"), client_order_id="sst-1-sl-1-ffff6666"
            ),
            previous_client_order_id=first.client_order_id,
        )
    )

    resting = await adapter.fetch_open_orders(SYMBOL)
    assert [order.client_order_id for order in resting] == ["sst-1-sl-1-ffff6666"]
    retired = await adapter.fetch_order(SYMBOL, client_order_id=first.client_order_id)
    assert retired.status is OrderStatus.CANCELLED


# ==========================================================================
# Money
# ==========================================================================


async def test_slippage_always_moves_the_price_against_us() -> None:
    adapter, _ = paper(slippage_bps=Decimal(10))

    await adapter.place_entry(entry())
    long_entry = (await adapter.fetch_positions())[0].entry_price
    assert long_entry == Decimal("72072"), "a buy pays more"

    await adapter.close_position(SYMBOL, Side.LONG, client_order_id="sst-1-close-0-dddd4444")
    await adapter.place_entry(entry(side=OrderSide.SELL, client_order_id="sst-2-entry-0-gggg7777"))
    short_entry = (await adapter.fetch_positions())[0].entry_price
    assert short_entry == Decimal("71928"), "a sell receives less"


async def test_a_taker_pays_more_than_a_maker() -> None:
    taker, _ = paper(taker_fee_bps=Decimal(5), maker_fee_bps=Decimal(2))
    maker, maker_data = paper(taker_fee_bps=Decimal(5), maker_fee_bps=Decimal(2))

    await taker.place_entry(entry())
    await maker.place_entry(entry(order_type=OrderType.LIMIT, price=Decimal("71000")))
    maker_data.prices[SYMBOL] = Decimal("70900")
    await maker.poll()

    taker_balance = (await taker.fetch_balance()).total
    maker_balance = (await maker.fetch_balance()).total

    assert taker_balance == Decimal("10000") - Decimal("0.36"), "720 notional at 5 bps"
    assert maker_balance == Decimal("10000") - Decimal("0.142"), "710 notional at 2 bps"


async def test_equity_follows_an_open_position_while_the_balance_does_not() -> None:
    """Sizing must use equity: an open loser reduces what is risk-able."""
    adapter, data = paper()
    await adapter.place_entry(entry())

    data.prices[SYMBOL] = Decimal("71000")
    balance = await adapter.fetch_balance()

    assert balance.total == Decimal("10000"), "nothing is realised yet"
    assert balance.equity == Decimal("9990")
    assert balance.sizing_base == Decimal("9990")


async def test_margin_is_held_against_an_open_position() -> None:
    adapter, _ = paper()
    await adapter.place_entry(entry())

    balance = await adapter.fetch_balance()
    assert balance.used == Decimal("144"), "720 notional at 5x"
    assert balance.free == Decimal("9856")


async def test_an_order_the_account_cannot_afford_is_refused() -> None:
    """The sizing bug that asks for a position several times the account."""
    adapter, _ = paper()

    with pytest.raises(InsufficientFundsError, match="free"):
        await adapter.place_entry(entry(amount=Decimal("1")))

    assert await adapter.fetch_positions() == ()


async def test_leverage_is_applied_before_the_order_is_checked_against_margin() -> None:
    """Otherwise the order is tested against the previous account setting."""
    adapter, _ = paper()

    # 1 BTC at 72000 needs 720 margin at 100x, which fits; at the default 5x it
    # would not.
    await adapter.place_entry(entry(amount=Decimal("1"), leverage=100))

    assert len(await adapter.fetch_positions()) == 1


async def test_an_order_below_the_venue_minimum_is_refused_here_too() -> None:
    adapter, _ = paper()

    with pytest.raises(InvalidOrderError):
        await adapter.place_entry(entry(amount=Decimal("0.00001")))


async def test_a_duplicate_client_order_id_is_refused_exactly_as_the_database_would() -> None:
    adapter, _ = paper()
    await adapter.place_entry(entry())

    with pytest.raises(InvalidOrderError, match="duplicate"):
        await adapter.place_entry(entry())


# ==========================================================================
# Bookkeeping
# ==========================================================================


async def test_every_fill_is_recorded_with_its_own_id() -> None:
    adapter, data = paper()
    await adapter.place_entry(entry())
    data.prices[SYMBOL] = Decimal("73000")
    await adapter.close_position(SYMBOL, Side.LONG, client_order_id="sst-1-close-0-dddd4444")

    fills = await adapter.fetch_my_trades(SYMBOL)

    assert len(fills) == 2
    assert len({fill.exchange_trade_id for fill in fills}) == 2
    assert fills[0].realized_pnl == Decimal(0)
    assert fills[1].realized_pnl == Decimal("10")


async def test_cancelling_an_order_that_is_already_gone_is_a_success() -> None:
    adapter, _ = paper()

    await adapter.cancel_order(SYMBOL, client_order_id="sst-1-entry-0-never")


async def test_cancel_all_clears_the_resting_orders_for_one_symbol() -> None:
    adapter, _ = paper()
    await adapter.place_entry(entry(stop_loss=StopSpec(trigger_price=Decimal("70000"))))

    await adapter.cancel_all(SYMBOL)

    assert await adapter.fetch_open_orders(SYMBOL) == ()
    assert len(await adapter.fetch_positions()) == 1, "the position is untouched"


async def test_an_order_can_be_found_by_our_own_id() -> None:
    adapter, _ = paper()
    await adapter.place_entry(entry())

    found = await adapter.find_order_by_client_id(SYMBOL, "sst-1-entry-0-aaaa1111")
    assert found is not None
    assert found.status is OrderStatus.FILLED
    assert await adapter.find_order_by_client_id(SYMBOL, "sst-9-entry-0-nope") is None


async def test_the_streams_report_what_happened() -> None:
    adapter, _ = paper()
    orders = adapter.stream_orders()
    fills = adapter.stream_fills()

    await adapter.place_entry(entry())

    order_event = await asyncio.wait_for(anext(orders), timeout=1)
    fill_event = await asyncio.wait_for(anext(fills), timeout=1)

    assert order_event.client_order_id == "sst-1-entry-0-aaaa1111"
    assert order_event.status is OrderStatus.FILLED
    assert fill_event.amount == Decimal("0.01")


async def test_the_clock_is_injectable_so_fills_can_be_dated() -> None:
    """A backtest needs its own timeline, not the wall clock."""
    frozen = datetime(2026, 8, 22, 12, 0, tzinfo=UTC)
    data = StaticMarketData({SYMBOL: BTC}, {SYMBOL: Decimal("72000")})
    adapter = PaperExchangeAdapter(
        PaperConfig(account_id=1, taker_fee_bps=Decimal(0), slippage_bps=Decimal(0)),
        data,
        clock=lambda: frozen,
    )

    await adapter.place_entry(entry(amount=Decimal("0.001")))

    fills = await adapter.fetch_my_trades(SYMBOL)
    assert fills[0].timestamp == frozen


async def test_paper_reports_itself_healthy_and_names_its_settle_asset() -> None:
    adapter, _ = paper()

    report = await adapter.health_check()

    assert report.ok
    assert report.settle_asset == "USDT"


# ==========================================================================
# Position mode
# ==========================================================================


async def test_in_hedge_mode_a_long_and_a_short_live_side_by_side() -> None:
    """Which is the point of hedge mode, and what one-way cannot express."""
    adapter, _ = paper(position_mode=PositionMode.HEDGE)

    await adapter.place_entry(entry())
    await adapter.place_entry(entry(side=OrderSide.SELL, client_order_id="sst-2-entry-0-bbbb2222"))

    positions = await adapter.fetch_positions()
    assert {position.side for position in positions} == {Side.LONG, Side.SHORT}
    assert all(position.contracts == Decimal("0.01") for position in positions)


async def test_in_one_way_mode_an_opposing_order_nets_off_the_position() -> None:
    """The same two orders, and a completely different account state."""
    adapter, data = paper(position_mode=PositionMode.ONEWAY)

    await adapter.place_entry(entry())
    data.prices[SYMBOL] = Decimal("73000")
    await adapter.place_entry(entry(side=OrderSide.SELL, client_order_id="sst-2-entry-0-bbbb2222"))

    assert await adapter.fetch_positions() == ()
    assert (await adapter.fetch_balance()).total == Decimal("10010"), (
        "the long was closed at a profit"
    )


async def test_in_one_way_mode_a_larger_opposing_order_flips_the_position() -> None:
    adapter, data = paper(position_mode=PositionMode.ONEWAY)

    await adapter.place_entry(entry(amount=Decimal("0.01")))
    data.prices[SYMBOL] = Decimal("73000")
    await adapter.place_entry(
        entry(
            side=OrderSide.SELL,
            amount=Decimal("0.03"),
            client_order_id="sst-2-entry-0-bbbb2222",
        )
    )

    positions = await adapter.fetch_positions()
    assert len(positions) == 1
    assert positions[0].side is Side.SHORT
    assert positions[0].contracts == Decimal("0.02"), "0.03 in, 0.01 spent closing the long"


async def test_closing_one_side_leaves_the_others_protection_alone() -> None:
    """In hedge mode the short's stop is none of the long's business."""
    adapter, _ = paper(position_mode=PositionMode.HEDGE)

    await adapter.place_entry(entry(stop_loss=StopSpec(trigger_price=Decimal("70000"))))
    await adapter.place_entry(
        entry(
            side=OrderSide.SELL,
            client_order_id="sst-2-entry-0-bbbb2222",
            stop_loss=StopSpec(trigger_price=Decimal("74000")),
        )
    )
    assert len(await adapter.fetch_open_orders(SYMBOL)) == 2

    await adapter.close_position(SYMBOL, Side.LONG, client_order_id="sst-1-close-0-dddd4444")

    resting = await adapter.fetch_open_orders(SYMBOL)
    assert len(resting) == 1, "the short is still open and still protected"
    assert resting[0].trigger_price == Decimal("74000")
    assert {position.side for position in await adapter.fetch_positions()} == {Side.SHORT}


async def test_a_reduce_only_leg_closes_the_side_it_faces() -> None:
    """A sell reduce-only closes a long; it must not touch a short."""
    adapter, data = paper(position_mode=PositionMode.HEDGE)
    await adapter.place_entry(entry())
    await adapter.place_entry(entry(side=OrderSide.SELL, client_order_id="sst-2-entry-0-bbbb2222"))

    await adapter.place_protective(
        protective(purpose=OrderPurpose.TP, trigger_price=Decimal("73000"))
    )
    data.prices[SYMBOL] = Decimal("73500")
    await adapter.poll()

    positions = await adapter.fetch_positions()
    assert {position.side for position in positions} == {Side.SHORT}


async def test_the_position_mode_cannot_change_under_an_open_position() -> None:
    """The mode decides what an open position means; venues refuse this too."""
    adapter, _ = paper()
    await adapter.place_entry(entry())

    with pytest.raises(InvalidOrderError, match="while a position is open"):
        await adapter.set_position_mode(hedge=True)


async def test_the_position_mode_is_reported_back() -> None:
    adapter, _ = paper(position_mode=PositionMode.HEDGE)

    assert await adapter.fetch_position_mode() is PositionMode.HEDGE

    await adapter.set_position_mode(hedge=False)
    assert await adapter.fetch_position_mode() is PositionMode.ONEWAY


# ---------------------------------------------------------------------------
# Candles
# ---------------------------------------------------------------------------


class TestIntrabarWick:
    """The case a scalar tick cannot pose at all.

    A bar whose low reaches the stop and whose high reaches the first target has
    genuinely touched both, and OHLC carries no path to say which came first.
    Driven by a single mark price the simulator can only ever see one of them,
    which quietly deletes the losing half of every such day.
    """

    async def test_a_bar_that_reaches_both_resolves_to_the_stop(self) -> None:
        adapter, data = paper(Decimal("72000"))
        await adapter.place_entry(entry(order_type=OrderType.MARKET))
        await adapter.place_bracket(
            BracketRequest(
                symbol=SYMBOL,
                legs=(
                    ProtectiveRequest(
                        symbol=SYMBOL,
                        side=OrderSide.SELL,
                        amount=Decimal("0.01"),
                        client_order_id="sst-1-sl-1-aaaaaaaa",
                        purpose=OrderPurpose.SL,
                        trigger_price=Decimal("70000"),
                    ),
                    ProtectiveRequest(
                        symbol=SYMBOL,
                        side=OrderSide.SELL,
                        amount=Decimal("0.01"),
                        client_order_id="sst-1-tp-1-bbbbbbbb",
                        purpose=OrderPurpose.TP,
                        trigger_price=Decimal("74000"),
                    ),
                ),
            )
        )

        # One bar that wicks down through the stop and up through the target.
        data.bar(SYMBOL, high=Decimal("74500"), low=Decimal("69500"), close=Decimal("73000"))
        await adapter.poll(SYMBOL)

        stop = await adapter.fetch_order(SYMBOL, client_order_id="sst-1-sl-1-aaaaaaaa")
        target = await adapter.fetch_order(SYMBOL, client_order_id="sst-1-tp-1-bbbbbbbb")
        assert stop.status is OrderStatus.FILLED
        # The stop closed the position, so the target has nothing left to reduce.
        assert target.status is not OrderStatus.FILLED
        assert not await adapter.fetch_positions()

    async def test_a_bar_that_reaches_only_the_target_takes_it(self) -> None:
        adapter, data = paper(Decimal("72000"))
        await adapter.place_entry(entry(order_type=OrderType.MARKET))
        await adapter.place_bracket(
            BracketRequest(
                symbol=SYMBOL,
                legs=(
                    ProtectiveRequest(
                        symbol=SYMBOL,
                        side=OrderSide.SELL,
                        amount=Decimal("0.01"),
                        client_order_id="sst-1-sl-1-aaaaaaaa",
                        purpose=OrderPurpose.SL,
                        trigger_price=Decimal("70000"),
                    ),
                    ProtectiveRequest(
                        symbol=SYMBOL,
                        side=OrderSide.SELL,
                        amount=Decimal("0.01"),
                        client_order_id="sst-1-tp-1-bbbbbbbb",
                        purpose=OrderPurpose.TP,
                        trigger_price=Decimal("74000"),
                    ),
                ),
            )
        )

        data.bar(SYMBOL, high=Decimal("74500"), low=Decimal("71800"), close=Decimal("74200"))
        await adapter.poll(SYMBOL)

        target = await adapter.fetch_order(SYMBOL, client_order_id="sst-1-tp-1-bbbbbbbb")
        assert target.status is OrderStatus.FILLED

    async def test_without_a_candle_nothing_changes(self) -> None:
        """A caller that only sets a price gets exactly the old behaviour.

        The scalar path is honest about being a lower bound; what it must not do
        is quietly become something else because candles exist elsewhere.
        """
        adapter, data = paper(Decimal("72000"))
        await adapter.place_entry(entry(order_type=OrderType.MARKET))
        await adapter.place_bracket(
            BracketRequest(
                symbol=SYMBOL,
                legs=(
                    ProtectiveRequest(
                        symbol=SYMBOL,
                        side=OrderSide.SELL,
                        amount=Decimal("0.01"),
                        client_order_id="sst-1-sl-1-aaaaaaaa",
                        purpose=OrderPurpose.SL,
                        trigger_price=Decimal("70000"),
                    ),
                ),
            )
        )

        data.prices[SYMBOL] = Decimal("71000")
        await adapter.poll(SYMBOL)
        stop = await adapter.fetch_order(SYMBOL, client_order_id="sst-1-sl-1-aaaaaaaa")
        assert stop.status is not OrderStatus.FILLED
        assert await adapter.fetch_positions()
