"""The ccxt adapter, against a stub venue.

No network. The stub answers with the shapes ccxt actually returns -- taken from
the response samples in ccxt's own `bingx.py` and from the live demo account this
project is built against -- so these tests exercise the parsing and the ordering
of calls, which is where adapters go wrong.

The two tests worth reading first are the direction-aware timeout mapping and
`test_the_stop_leg_is_placed_before_the_targets`. Everything else is bookkeeping;
those two are the safety properties.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from typing import Any

import ccxt
import pytest

from src.domain.enums import (
    MarginMode,
    OrderPurpose,
    OrderSide,
    OrderStatus,
    OrderType,
    PositionMode,
    Side,
)
from src.exchanges.bingx import BingXAdapter
from src.exchanges.capabilities import Capabilities
from src.exchanges.ccxt_base import (
    AdapterConfig,
    _precision_to_step,
    decimal_or_zero,
    normalize_error,
    to_decimal,
    to_order_status,
)
from src.exchanges.errors import (
    AmbiguousResultError,
    AuthError,
    ExchangeError,
    ExchangeUnavailableError,
    InsufficientFundsError,
    InvalidOrderError,
    NotSupportedError,
    OrderNotFoundError,
    PermissionDeniedError,
    RateLimitedError,
    SymbolNotSupportedError,
    TransientExchangeError,
)
from src.exchanges.models import RoundDir
from src.exchanges.port import (
    AmendStopRequest,
    BracketRequest,
    EntryRequest,
    ProtectiveRequest,
    StopSpec,
)
from tests.support.ccxt_stub import SYMBOL, calls_named, make_adapter

pytestmark = pytest.mark.unit


# ==========================================================================
# Error normalisation
# ==========================================================================


def test_the_same_timeout_means_two_different_things() -> None:
    """The most consequential distinction in the exchange layer.

    On a read it is a blip worth retrying. On a write the order may be live, and
    retrying is how one signal becomes two positions.
    """
    timeout = ccxt.RequestTimeout("timed out")

    on_read = normalize_error(timeout, venue="bingx", mutating=False)
    on_write = normalize_error(timeout, venue="bingx", mutating=True)

    assert isinstance(on_read, TransientExchangeError)
    assert isinstance(on_write, AmbiguousResultError)
    assert not isinstance(on_write, TransientExchangeError), "an ambiguity is not retryable"


@pytest.mark.parametrize(
    ("ccxt_error", "expected"),
    [
        # The subclass must win over its parent, or a permission problem reads
        # as a bad key and gets "fixed" by re-entering correct credentials.
        (ccxt.PermissionDenied("no futures permission"), PermissionDeniedError),
        (ccxt.AuthenticationError("bad signature"), AuthError),
        (ccxt.OrderNotFound("gone"), OrderNotFoundError),
        (ccxt.InvalidOrder("bad shape"), InvalidOrderError),
        (ccxt.InsufficientFunds("no margin"), InsufficientFundsError),
        (ccxt.BadSymbol("no such market"), SymbolNotSupportedError),
        (ccxt.NotSupported("not implemented"), NotSupportedError),
        (ccxt.RateLimitExceeded("slow down"), RateLimitedError),
        (ccxt.DDoSProtection("slow down"), RateLimitedError),
        (ccxt.OnMaintenance("back soon"), ExchangeUnavailableError),
        (ccxt.ExchangeNotAvailable("503"), ExchangeUnavailableError),
    ],
)
def test_every_ccxt_error_becomes_one_of_ours(
    ccxt_error: BaseException, expected: type[ExchangeError]
) -> None:
    assert isinstance(normalize_error(ccxt_error, venue="bingx", mutating=False), expected)


def test_an_unclassified_error_is_treated_as_terminal() -> None:
    """Guessing "retryable" about an error we have not classified makes a loop."""
    error = normalize_error(ccxt.ExchangeError("something new"), venue="bingx", mutating=False)

    assert isinstance(error, ExchangeError)
    assert not isinstance(error, TransientExchangeError)


def test_one_of_our_errors_passes_through_unchanged() -> None:
    original = InvalidOrderError("already ours")
    assert normalize_error(original, venue="bingx", mutating=True) is original


@pytest.mark.parametrize("mutating", [False, True])
def test_a_bingx_ban_is_a_rate_limit_that_lasts_until_the_venue_says(mutating: bool) -> None:
    """The payload the demo account got, verbatim but for the ids: ccxt raised it
    as a bare ``OperationFailed``, which read as terminal and was asked again on
    every tick of every loop for the whole ban."""
    banned = ccxt.OperationFailed(
        'bingx {"code":100410,"msg":"code:100410:The endpoint trigger frequency limit rule '
        'is currently in the disabled period and will be unblocked after 1789329977680",'
        '"timestamp":1789329909683}'
    )
    error = normalize_error(banned, venue="bingx", mutating=mutating)

    assert isinstance(error, RateLimitedError)
    # Measured on the venue's clock: unblock minus the venue's own timestamp.
    assert error.context["retry_after"] == pytest.approx(67.997)


def test_a_bare_rate_limited_ban_still_waits() -> None:
    banned = ccxt.OperationFailed('bingx {"code":100410,"msg":"rate limited","timestamp":1}')
    error = normalize_error(banned, venue="bingx", mutating=False)
    assert isinstance(error, RateLimitedError)
    assert error.context["retry_after"] == 30.0


# ==========================================================================
# Conversions
# ==========================================================================


def test_floats_cross_the_boundary_through_str() -> None:
    """Decimal(0.1) is not 0.1, and prices are compared against tick sizes."""
    assert to_decimal(0.1) == Decimal("0.1")
    assert to_decimal("72286.0") == Decimal("72286.0")
    assert to_decimal(None) is None
    assert to_decimal("") is None
    assert to_decimal("not a number") is None
    assert decimal_or_zero(None) == Decimal(0)


def test_precision_is_read_the_way_the_venue_reports_it() -> None:
    """TICK_SIZE 0.1 and DECIMAL_PLACES 1 mean the same thing, written differently.

    Reading one as the other is wrong by orders of magnitude.
    """
    assert _precision_to_step(0.1, tick_size_mode=True) == Decimal("0.1")
    assert _precision_to_step(1, tick_size_mode=False) == Decimal("0.1")
    assert _precision_to_step(8, tick_size_mode=False) == Decimal("1E-8")
    assert _precision_to_step(None, tick_size_mode=True) == Decimal(0)


def test_a_partly_filled_order_is_not_merely_open() -> None:
    assert (
        to_order_status("open", filled=Decimal("0.5"), amount=Decimal(1))
        is OrderStatus.PARTIALLY_FILLED
    )
    assert to_order_status("open", filled=Decimal(0), amount=Decimal(1)) is OrderStatus.OPEN
    assert to_order_status("closed", filled=Decimal(1), amount=Decimal(1)) is OrderStatus.FILLED


def test_an_unrecognised_status_becomes_a_question_not_a_guess() -> None:
    """The reconciler knows what to do with UNKNOWN; a wrong guess retires a live order."""
    assert to_order_status("something-new", filled=Decimal(0), amount=Decimal(1)) is (
        OrderStatus.UNKNOWN
    )
    assert to_order_status(None, filled=Decimal(0), amount=Decimal(1)) is OrderStatus.UNKNOWN


# ==========================================================================
# Markets
# ==========================================================================


async def test_markets_become_symbol_specs_with_the_venues_real_numbers() -> None:
    adapter, _ = make_adapter()
    await adapter.start()

    spec = adapter.spec(SYMBOL)
    assert spec.tick_size == Decimal("0.1")
    assert spec.step_size == Decimal("0.0001")
    assert spec.min_qty == Decimal("0.0001")
    assert spec.min_notional == Decimal("2.0")
    assert spec.max_leverage == 125
    assert spec.exchange_symbol == "BTC-USDT"


async def test_spot_markets_and_gridless_markets_are_left_out() -> None:
    """A market with no tick size cannot be rounded, so it is not tradable.

    The reference fabricated a default spec on failure -- a tick of 0.0001 for
    every symbol including BTC -- and every number downstream was then wrong.
    """
    adapter, _ = make_adapter()
    await adapter.start()

    assert adapter.symbols == (SYMBOL,)
    with pytest.raises(SymbolNotSupportedError):
        adapter.spec("GRID/USDT:USDT")


def test_asking_for_a_spec_before_loading_markets_is_an_error() -> None:
    adapter, _ = make_adapter()
    with pytest.raises(SymbolNotSupportedError, match="not been loaded"):
        adapter.spec(SYMBOL)


async def test_rounding_goes_through_the_venues_grid() -> None:
    adapter, _ = make_adapter()
    await adapter.start()

    assert adapter.round_price(SYMBOL, Decimal("72286.07"), direction=RoundDir.UP) == Decimal(
        "72286.1"
    )
    assert adapter.round_amount(SYMBOL, Decimal("0.00019"), direction=RoundDir.DOWN) == Decimal(
        "0.0001"
    )


# ==========================================================================
# Balance
# ==========================================================================


async def test_the_settle_asset_is_discovered_not_assumed() -> None:
    """BingX demo funds accounts in VST.

    Code that reads balance["USDT"] finds nothing, sizes every position at zero
    and places no orders -- without raising anything at all.
    """
    adapter, _ = make_adapter()

    balance = await adapter.fetch_balance()

    assert balance.settle_asset == "VST"
    assert balance.total == Decimal("100000.0")
    assert balance.free == Decimal("99000.0")


async def test_sizing_uses_equity_rather_than_balance_where_the_venue_reports_it() -> None:
    """An open loser reduces what is actually risk-able."""
    adapter, _ = make_adapter(BingXAdapter)

    balance = await adapter.fetch_balance()

    assert balance.equity == Decimal("100123.45")
    assert balance.sizing_base == Decimal("100123.45")


async def test_without_an_equity_figure_sizing_falls_back_to_the_total() -> None:
    adapter, _ = make_adapter()  # the generic adapter reads no venue payload

    balance = await adapter.fetch_balance()

    assert balance.equity is None
    assert balance.sizing_base == Decimal("100000.0")


# ==========================================================================
# Entries
# ==========================================================================


async def test_the_stop_rides_on_the_entry_order() -> None:
    """The naked window is zero by construction, not by reacting quickly."""
    adapter, fake = make_adapter()
    await adapter.start()

    ack = await adapter.place_entry(
        EntryRequest(
            symbol=SYMBOL,
            side=OrderSide.BUY,
            amount=Decimal("0.001"),
            client_order_id="sst-1-entry-0-abcd1234",
            stop_loss=StopSpec(trigger_price=Decimal("70000")),
        )
    )

    (_, order_type, side, amount, price, params) = calls_named(fake, "create_order")[0]
    assert order_type == "market"
    assert side == "buy"
    assert amount == 0.001
    assert price is None
    assert params["clientOrderId"] == "sst-1-entry-0-abcd1234"
    assert params["stopLoss"]["triggerPrice"] == 70000.0
    assert ack.stop_attached
    assert ack.exchange_order_id == "1001"


async def test_a_venue_that_cannot_attach_a_stop_says_so_rather_than_dropping_it() -> None:
    """Silently placing a naked entry is the failure this project exists to avoid."""
    adapter, _ = make_adapter()
    await adapter.start()
    adapter.capabilities = Capabilities(stop_order=True, trigger_order=True)

    with pytest.raises(NotSupportedError, match="cannot attach a stop"):
        await adapter.place_entry(
            EntryRequest(
                symbol=SYMBOL,
                side=OrderSide.BUY,
                amount=Decimal("0.001"),
                client_order_id="sst-1-entry-0-abcd1234",
                stop_loss=StopSpec(trigger_price=Decimal("70000")),
            )
        )


async def test_an_entry_above_the_market_is_a_stop_entry_not_a_limit() -> None:
    """As a limit it fills instantly at a price the signal did not ask for."""
    adapter, fake = make_adapter()
    await adapter.start()

    await adapter.place_entry(
        EntryRequest(
            symbol=SYMBOL,
            side=OrderSide.BUY,
            amount=Decimal("0.001"),
            client_order_id="sst-1-entry-0-abcd1234",
            order_type=OrderType.STOP_MARKET,
            trigger_price=Decimal("73000"),
        )
    )

    (_, order_type, _, _, _, params) = calls_named(fake, "create_order")[0]
    assert order_type == "market"
    assert params["triggerPrice"] == 73000.0


async def test_an_entry_for_an_unknown_symbol_never_reaches_the_venue() -> None:
    adapter, fake = make_adapter()
    await adapter.start()

    with pytest.raises(SymbolNotSupportedError):
        await adapter.place_entry(
            EntryRequest(
                symbol="NOPE/USDT:USDT",
                side=OrderSide.BUY,
                amount=Decimal("1"),
                client_order_id="sst-1-entry-0-abcd1234",
            )
        )
    assert calls_named(fake, "create_order") == []


async def test_an_order_that_times_out_is_ambiguous_and_is_attempted_once() -> None:
    adapter, fake = make_adapter()
    await adapter.start()
    fake.raise_on_create = ccxt.RequestTimeout("gateway timeout")

    with pytest.raises(AmbiguousResultError, match="client order id"):
        await adapter.place_entry(
            EntryRequest(
                symbol=SYMBOL,
                side=OrderSide.BUY,
                amount=Decimal("0.001"),
                client_order_id="sst-1-entry-0-abcd1234",
            )
        )

    assert len(calls_named(fake, "create_order")) == 1, "a write is never retried"


# ==========================================================================
# Brackets
# ==========================================================================


def bracket() -> BracketRequest:
    return BracketRequest(
        symbol=SYMBOL,
        legs=(
            ProtectiveRequest(
                symbol=SYMBOL,
                side=OrderSide.SELL,
                amount=Decimal("0.0005"),
                client_order_id="sst-1-tp-0-aaaa1111",
                purpose=OrderPurpose.TP,
                trigger_price=Decimal("80000"),
            ),
            ProtectiveRequest(
                symbol=SYMBOL,
                side=OrderSide.SELL,
                amount=Decimal("0.0005"),
                client_order_id="sst-1-tp-1-bbbb2222",
                purpose=OrderPurpose.TP,
                trigger_price=Decimal("85000"),
            ),
            ProtectiveRequest(
                symbol=SYMBOL,
                side=OrderSide.SELL,
                amount=Decimal("0.001"),
                client_order_id="sst-1-sl-0-cccc3333",
                purpose=OrderPurpose.SL,
                trigger_price=Decimal("70000"),
            ),
        ),
    )


async def test_the_stop_leg_is_placed_before_the_targets() -> None:
    """Ordering is the safety property: the missing stop is the emergency."""
    adapter, fake = make_adapter()
    await adapter.start()

    ack = await adapter.place_bracket(bracket())

    placed = [
        params["clientOrderId"] for (_, _, _, _, _, params) in calls_named(fake, "create_order")
    ]
    assert placed[0] == "sst-1-sl-0-cccc3333"
    assert ack.complete
    assert ack.stop_is_live


async def test_every_protective_leg_is_reduce_only() -> None:
    """An oversized leg must close the position, never flip it."""
    adapter, fake = make_adapter()
    await adapter.start()

    await adapter.place_bracket(bracket())

    for _, _, _, _, _, params in calls_named(fake, "create_order"):
        assert params["reduceOnly"] is True


async def test_a_stop_leg_and_a_target_leg_use_different_venue_parameters() -> None:
    adapter, fake = make_adapter()
    await adapter.start()

    await adapter.place_bracket(bracket())

    stop_params = calls_named(fake, "create_order")[0][5]
    target_params = calls_named(fake, "create_order")[1][5]
    assert "stopLossPrice" in stop_params
    assert "takeProfitPrice" in target_params


async def test_a_failed_target_is_reported_without_losing_the_stop() -> None:
    """One is a disappointment; the caller must be able to tell which happened."""
    adapter, fake = make_adapter()
    await adapter.start()

    original = fake.create_order
    seen: list[str] = []

    async def flaky(*args: Any, **kwargs: Any) -> Any:
        params = args[5] if len(args) > 5 else kwargs.get("params", {})
        seen.append(params["clientOrderId"])
        if params["clientOrderId"] == "sst-1-tp-1-bbbb2222":
            raise ccxt.InvalidOrder("below minimum notional")
        return await original(*args, **kwargs)

    fake.create_order = flaky  # type: ignore[method-assign]

    ack = await adapter.place_bracket(bracket())

    assert not ack.complete
    assert ack.stop_is_live
    assert [f.client_order_id for f in ack.failed] == ["sst-1-tp-1-bbbb2222"]
    assert len(ack.placed) == 2


async def test_an_ambiguous_leg_is_reported_unknown_rather_than_failed() -> None:
    """Reporting an unknown leg as failed would invite a retry that doubles it."""
    adapter, fake = make_adapter()
    await adapter.start()
    fake.raise_on_create = ccxt.RequestTimeout("timed out")

    ack = await adapter.place_bracket(bracket())

    assert not ack.complete
    assert not ack.placed, "nothing was confirmed"
    assert not ack.failed, "unknown is not refused"
    assert [leg.client_order_id for leg in ack.unknown] == ["sst-1-sl-0-cccc3333"]


async def test_an_ambiguous_target_does_not_discard_the_stop_that_was_placed() -> None:
    """The bug this category exists for.

    The legs go up one at a time and the stop goes first, so by the time a
    take-profit times out the stop is already confirmed and sitting in
    `placed`. This used to `raise`, which threw that away -- and the caller,
    handed only an exception, marked *every* leg UNKNOWN. So a stop the venue
    had definitely accepted was recorded as in doubt, the trade read as
    unprotected, and the next sync found no live stop of ours and placed a
    second one over the first.
    """
    adapter, fake = make_adapter()
    await adapter.start()

    original = fake.create_order

    async def flaky(*args: Any, **kwargs: Any) -> Any:
        params = args[5] if len(args) > 5 else kwargs.get("params", {})
        if params["clientOrderId"] == "sst-1-tp-1-bbbb2222":
            raise ccxt.RequestTimeout("timed out")
        return await original(*args, **kwargs)

    fake.create_order = flaky  # type: ignore[method-assign]

    ack = await adapter.place_bracket(bracket())

    assert not ack.complete
    assert ack.stop_is_live, "the stop was acknowledged and must stay acknowledged"
    assert [leg.client_order_id for leg in ack.unknown] == ["sst-1-tp-1-bbbb2222"]
    assert not ack.failed
    # The stop and the rung before the ambiguous one, both confirmed. Anything
    # after it is never sent -- not sent is not the same as in doubt, and the
    # caller records those as `not_placed`.
    assert [a.client_order_id for a in ack.placed] == [
        "sst-1-sl-0-cccc3333",
        "sst-1-tp-0-aaaa1111",
    ]


# ==========================================================================
# Amending and closing
# ==========================================================================


async def test_a_stop_is_replaced_before_the_old_one_is_cancelled() -> None:
    """Cancelling first leaves the position unprotected for a round trip."""
    adapter, fake = make_adapter()
    await adapter.start()

    await adapter.amend_stop(
        AmendStopRequest(
            replacement=ProtectiveRequest(
                symbol=SYMBOL,
                side=OrderSide.SELL,
                amount=Decimal("0.001"),
                client_order_id="sst-1-sl-1-dddd4444",
                purpose=OrderPurpose.SL,
                trigger_price=Decimal("72000"),
            ),
            previous_exchange_order_id="1001",
        )
    )

    order = [name for name, _ in fake.calls if name in ("create_order", "cancel_order")]
    assert order == ["create_order", "cancel_order"]


async def test_a_stale_stop_that_will_not_cancel_does_not_fail_the_amend() -> None:
    """Two live stops is over-protected, which is safe; the reconciler tidies up."""
    adapter, fake = make_adapter()
    await adapter.start()
    fake.raise_on_cancel = ccxt.ExchangeError("cannot cancel right now")

    ack = await adapter.amend_stop(
        AmendStopRequest(
            replacement=ProtectiveRequest(
                symbol=SYMBOL,
                side=OrderSide.SELL,
                amount=Decimal("0.001"),
                client_order_id="sst-1-sl-1-dddd4444",
                purpose=OrderPurpose.SL,
                trigger_price=Decimal("72000"),
            ),
            previous_exchange_order_id="1001",
        )
    )

    assert ack.exchange_order_id is not None


async def test_closing_without_an_amount_closes_what_is_actually_open() -> None:
    adapter, fake = make_adapter()
    await adapter.start()
    fake.positions = [
        {
            "symbol": SYMBOL,
            "side": "long",
            "contracts": 0.0037,
            "entryPrice": 72_000.0,
            "markPrice": 72_100.0,
            "leverage": 5,
        }
    ]

    await adapter.close_position(SYMBOL, Side.LONG, client_order_id="sst-1-close-0-eeee5555")

    (_, order_type, side, amount, _, params) = calls_named(fake, "create_order")[0]
    assert order_type == "market"
    assert side == "sell", "closing a long is a sell"
    assert amount == 0.0037
    assert params["reduceOnly"] is True


async def test_closing_a_position_that_is_not_open_is_an_error_not_a_new_position() -> None:
    adapter, fake = make_adapter()
    await adapter.start()

    with pytest.raises(OrderNotFoundError):
        await adapter.close_position(SYMBOL, Side.LONG, client_order_id="sst-1-close-0-eeee5555")
    assert calls_named(fake, "create_order") == []


# ==========================================================================
# Cancelling and reading
# ==========================================================================


async def test_cancelling_an_order_that_is_already_gone_is_a_success() -> None:
    """The caller wants the order not to exist. It does not."""
    adapter, fake = make_adapter()
    await adapter.start()
    fake.raise_on_cancel = ccxt.OrderNotFound("already filled")

    await adapter.cancel_order(SYMBOL, client_order_id="sst-1-tp-0-aaaa1111", exchange_order_id="9")


async def test_cancelling_by_client_order_id_passes_it_to_the_venue() -> None:
    adapter, fake = make_adapter()
    await adapter.start()

    await adapter.cancel_order(SYMBOL, client_order_id="sst-1-tp-0-aaaa1111")

    (order_id, _, params) = calls_named(fake, "cancel_order")[0]
    assert order_id == "sst-1-tp-0-aaaa1111"
    assert params["clientOrderId"] == "sst-1-tp-0-aaaa1111"


async def test_an_order_is_found_by_our_own_id_by_sweeping_when_the_venue_cannot_look_it_up() -> (
    None
):
    """BingX has no fetchOrderWithClientOrderId, so this is the recovery path."""
    adapter, fake = make_adapter()
    await adapter.start()
    fake.closed_orders = [
        {
            "id": "1001",
            "clientOrderId": "sst-1-entry-0-abcd1234",
            "symbol": SYMBOL,
            "type": "market",
            "side": "buy",
            "status": "closed",
            "amount": 0.001,
            "filled": 0.001,
            "average": 72_100.0,
        }
    ]

    found = await adapter.find_order_by_client_id(SYMBOL, "sst-1-entry-0-abcd1234")

    assert found is not None
    assert found.exchange_order_id == "1001"
    assert found.status is OrderStatus.FILLED
    assert found.average == Decimal("72100.0")


async def test_an_order_the_venue_never_saw_is_reported_as_absent_not_as_an_error() -> None:
    """After a timeout, "nothing was placed" is the answer that matters."""
    adapter, _ = make_adapter()
    await adapter.start()

    assert await adapter.find_order_by_client_id(SYMBOL, "sst-1-entry-0-abcd1234") is None


async def test_fetching_an_order_with_neither_id_present_raises_order_not_found() -> None:
    adapter, _ = make_adapter()
    await adapter.start()

    with pytest.raises(OrderNotFoundError):
        await adapter.fetch_order(SYMBOL, client_order_id="sst-1-entry-0-abcd1234")


async def test_fills_carry_the_venues_own_realised_pnl() -> None:
    """Trusted over anything we compute: it is the number the balance moved by."""
    adapter, fake = make_adapter()
    await adapter.start()
    fake.my_trades = [
        {
            "id": "77",
            "order": "1001",
            "symbol": SYMBOL,
            "side": "sell",
            "price": 73_000.0,
            "amount": 0.001,
            "takerOrMaker": "taker",
            "fee": {"cost": 0.0365, "currency": "VST"},
            "timestamp": 1_755_000_000_000,
            "info": {"realizedPnl": "0.9"},
        }
    ]

    fills = await adapter.fetch_my_trades(SYMBOL)

    assert len(fills) == 1
    assert fills[0].realized_pnl == Decimal("0.9")
    assert fills[0].fee == Decimal("0.0365")
    assert fills[0].is_maker is False


async def test_a_bingx_fill_is_read_from_its_payload_not_from_ccxts_guess() -> None:
    """``/trade/allFillOrders`` has no trade id, and ccxt's ``amount`` is not the size.

    The generic mapping dropped every such fill for want of an id, so a
    position the venue stopped out was booked at 0.00 -- trades 26 and 51 on
    the client's account, 2026-09-15. The payload below is the shape BingX's
    demo returned for trade 26's stop, with ``tradingUnit=COIN``.
    """
    adapter, fake = make_adapter(BingXAdapter)
    await adapter.start()
    fake.my_trades = [
        {
            "id": None,
            "order": "2099731550527557632",
            "symbol": SYMBOL,
            "side": "sell",
            "price": 0.12986,
            "amount": 1059495.86,
            "timestamp": 1_789_450_000_000,
            "fee": {"cost": 4.354126, "currency": "VST"},
            "info": {
                "orderId": "2099731550527557632",
                "volume": "67056.7",
                "price": "0.12986",
                "commission": "-4.354126",
                "currency": "VST",
                "positionSide": "LONG",
                "type": "STOP",
                "filledTm": "2026-09-15T05:26:27.000Z",
            },
        }
    ]

    fills = await adapter.fetch_my_trades(SYMBOL)

    assert len(fills) == 1
    fill = fills[0]
    assert fill.amount == Decimal("67056.7")
    assert fill.price == Decimal("0.12986")
    assert fill.fee == Decimal("4.354126")
    assert fill.exchange_order_id == "2099731550527557632"
    assert fill.position_side is Side.LONG
    assert fill.venue_order_type == "STOP"
    # Asked in coins: in contracts the same fill is 670567.
    call = next(args for name, args in fake.calls if name == "fetch_my_trades")
    assert call[3] == {"tradingUnit": "COIN"}


async def test_positions_are_reported_with_their_direction_and_size() -> None:
    adapter, fake = make_adapter()
    await adapter.start()
    fake.positions = [
        {"symbol": SYMBOL, "side": "short", "contracts": -0.002, "entryPrice": 72_000.0},
        {"symbol": SYMBOL, "side": "long", "contracts": 0.0},
    ]

    positions = await adapter.fetch_positions()

    assert len(positions) == 1, "a flat position is not a position"
    assert positions[0].side is Side.SHORT
    assert positions[0].contracts == Decimal("0.002"), "size is reported unsigned"


# ==========================================================================
# Account configuration
# ==========================================================================


async def test_setting_a_margin_mode_that_is_already_set_is_not_a_failure() -> None:
    adapter, _ = make_adapter()
    await adapter.start()

    await adapter.set_margin_mode(SYMBOL, MarginMode.ISOLATED)  # does not raise


async def test_bingx_needs_a_side_on_set_leverage() -> None:
    """ccxt raises ArgumentsRequired without it, which reads like a ccxt bug."""
    adapter, fake = make_adapter(BingXAdapter)
    await adapter.start()

    await adapter.set_leverage(SYMBOL, 5)

    (leverage, symbol, params) = calls_named(fake, "set_leverage")[0]
    assert leverage == 5
    assert symbol == SYMBOL
    assert params == {"side": "BOTH"}


async def test_bingx_stops_watch_the_mark_price() -> None:
    """A stop on the last-traded price is picked off by a wick."""
    adapter, fake = make_adapter(BingXAdapter)
    await adapter.start()

    await adapter.place_entry(
        EntryRequest(
            symbol=SYMBOL,
            side=OrderSide.BUY,
            amount=Decimal("0.001"),
            client_order_id="sst-1-entry-0-abcd1234",
            stop_loss=StopSpec(trigger_price=Decimal("70000")),
        )
    )

    params = calls_named(fake, "create_order")[0][5]
    assert params["stopLoss"]["workingType"] == "MARK_PRICE"


async def test_bingx_says_plainly_that_it_cannot_list_trades_across_symbols() -> None:
    adapter, _ = make_adapter(BingXAdapter)
    await adapter.start()

    with pytest.raises(NotSupportedError, match="per symbol"):
        await adapter.fetch_my_trades()


def test_credentials_do_not_appear_in_a_config_repr() -> None:
    """Configs get logged, repr'd and put in tracebacks."""
    config = AdapterConfig(
        account_id=1, exchange_id="bingx", api_key="REALKEY", api_secret="REALSECRET"
    )

    text = repr(config)
    assert "REALKEY" not in text
    assert "REALSECRET" not in text
    assert "***" in text


def test_the_demo_environment_is_selected_at_construction() -> None:
    """On BingX this switch is the difference between VST and real money."""
    adapter, fake = make_adapter()
    assert fake.sandbox is True
    assert adapter.capabilities.demo_environment


async def test_the_venues_position_mode_is_read_not_assumed() -> None:
    """Found by running the bracket demo against the real demo account.

    A BingX account in hedge mode rejects every order with a complaint about a
    `PositionSide` field that no call site here sets -- an error that points at
    the wrong thing entirely. Reading the mode makes it one clear sentence.
    """
    adapter, fake = make_adapter(BingXAdapter)
    await adapter.start()

    assert await adapter.fetch_position_mode() is PositionMode.ONEWAY

    fake.hedged = True
    assert await adapter.fetch_position_mode() is PositionMode.HEDGE


async def test_a_venue_that_will_not_report_its_position_mode_says_so() -> None:
    adapter, _ = make_adapter()
    await adapter.start()
    adapter.capabilities = replace(adapter.capabilities, fetch_position_mode=False)

    with pytest.raises(NotSupportedError, match="position mode"):
        await adapter.fetch_position_mode()


# ==========================================================================
# Position mode on the wire
# ==========================================================================


async def test_a_one_way_account_sends_no_hedge_flag() -> None:
    adapter, fake = make_adapter(BingXAdapter)
    await adapter.start()

    await adapter.place_entry(
        EntryRequest(
            symbol=SYMBOL,
            side=OrderSide.BUY,
            amount=Decimal("0.001"),
            client_order_id="sst-1-entry-0-abcd1234",
        )
    )

    assert "hedged" not in calls_named(fake, "create_order")[0][5]


async def test_a_hedge_account_tells_ccxt_so_on_every_write() -> None:
    """Without it ccxt sends positionSide=BOTH and BingX rejects the order.

    The venue's complaint names a `PositionSide` field that no call site here
    sets, which is why this is carried by the adapter rather than left to a
    caller to remember.
    """
    adapter, fake = make_adapter(BingXAdapter, position_mode=PositionMode.HEDGE)
    await adapter.start()
    fake.positions = [{"symbol": SYMBOL, "side": "long", "contracts": 0.001}]

    await adapter.place_entry(
        EntryRequest(
            symbol=SYMBOL,
            side=OrderSide.BUY,
            amount=Decimal("0.001"),
            client_order_id="sst-1-entry-0-abcd1234",
        )
    )
    await adapter.place_protective(
        ProtectiveRequest(
            symbol=SYMBOL,
            side=OrderSide.SELL,
            amount=Decimal("0.001"),
            client_order_id="sst-1-sl-0-cccc3333",
            purpose=OrderPurpose.SL,
            trigger_price=Decimal("70000"),
        )
    )
    await adapter.close_position(SYMBOL, Side.LONG, client_order_id="sst-1-close-0-eeee5555")

    for _, _, _, _, _, params in calls_named(fake, "create_order"):
        assert params["hedged"] is True


async def test_hedge_mode_sets_leverage_on_both_sides() -> None:
    """Leverage belongs to a position side, and half-applied only shows up on the loser."""
    adapter, fake = make_adapter(BingXAdapter, position_mode=PositionMode.HEDGE)
    await adapter.start()

    await adapter.set_leverage(SYMBOL, 5)

    assert [params["side"] for _, _, params in calls_named(fake, "set_leverage")] == [
        "LONG",
        "SHORT",
    ]


async def test_one_way_mode_sets_leverage_once() -> None:
    adapter, fake = make_adapter(BingXAdapter)
    await adapter.start()

    await adapter.set_leverage(SYMBOL, 5)

    assert [params["side"] for _, _, params in calls_named(fake, "set_leverage")] == ["BOTH"]


class TestAlreadyGone:
    """Cancelling an order that is not there must stay idempotent.

    Found against the BingX demo account: the venue answers a cancel for an
    order it has already filled with its own code 109400, and ccxt raises its
    generic ``ExchangeError`` rather than ``OrderNotFound``. The tolerated case
    was therefore not tolerated, and every reconciler pass would have raised
    over an order that was simply gone.
    """

    def test_the_base_adapter_recognises_ccxts_own_type(self) -> None:
        adapter, _fake = make_adapter()
        assert adapter._is_missing_order(ccxt.OrderNotFound("gone"))
        assert not adapter._is_missing_order(ccxt.ExchangeError("something else"))

    @pytest.mark.parametrize(
        "message",
        [
            'bingx {"code":109400,"msg":"order not exist","data":{}}',
            "ExchangeError: Order not exist",
        ],
    )
    def test_bingx_recognises_its_own_wording(self, message: str) -> None:
        adapter, _fake = make_adapter(BingXAdapter)
        assert adapter._is_missing_order(ccxt.ExchangeError(message))

    def test_bingx_still_recognises_the_standard_type(self) -> None:
        adapter, _fake = make_adapter(BingXAdapter)
        assert adapter._is_missing_order(ccxt.OrderNotFound("gone"))

    def test_bingx_does_not_swallow_an_unrelated_error(self) -> None:
        """Matching on the payload is meant to catch one case, not to make every
        failed cancel look like a success."""
        adapter, _fake = make_adapter(BingXAdapter)
        assert not adapter._is_missing_order(
            ccxt.ExchangeError('bingx {"code":100004,"msg":"insufficient margin"}')
        )

    def test_the_code_alone_is_not_enough(self) -> None:
        """109400 is not "order not found" -- it is whatever BingX feels like.

        The same code carries the hedge-mode complaint, which arrived on every
        entry order for a week on the client's box. While this matched the bare
        code, a cancel that met that rejection would have been read as "already
        gone" -- and the reconciler would have written off a protective order
        that was still resting on the venue. A stop believed cancelled and
        actually live is the worst state this system has.
        """
        adapter, _fake = make_adapter(BingXAdapter)
        hedge_complaint = (
            'bingx {"code":109400,"msg":"In the Hedge mode, the \'PositionSide\' field '
            'can only be set to LONG or SHORT.","data":{}}'
        )
        assert not adapter._is_missing_order(ccxt.ExchangeError(hedge_complaint))


class TestTheVenueDecidesTheOrderShape:
    """The bug that made the bot place no trades at all, for a week.

    `ExchangeAccount.position_mode` defaults to `oneway`; nobody had reason to
    change it; the client's BingX account was in hedge mode. So `_mode_params()`
    sent no `hedged` flag, ccxt filled in `positionSide=BOTH`, and every entry
    came back

        109400  In the Hedge mode, the 'PositionSide' field can only be set to
                LONG or SHORT

    The bot announced "order registered" and the venue had refused it. Nothing
    on the path a signal takes had ever asked the venue which mode it was in --
    `check_alignment` had asked since phase 2, from an operator script only.
    """

    async def test_a_row_that_says_one_way_follows_a_hedge_venue(self) -> None:
        adapter, fake = make_adapter(BingXAdapter)
        fake.hedged = True  # the venue, disagreeing with the row

        await adapter.start()

        assert adapter.position_mode is PositionMode.HEDGE
        assert adapter.declared_position_mode is PositionMode.ONEWAY
        assert adapter.position_mode_on_venue is PositionMode.HEDGE

    async def test_and_so_the_order_carries_the_flag_ccxt_needs(self) -> None:
        """The whole point: the next entry is shaped the way the venue accepts."""
        adapter, fake = make_adapter(BingXAdapter)
        fake.hedged = True
        await adapter.start()

        await adapter.place_entry(
            EntryRequest(
                symbol=SYMBOL,
                side=OrderSide.BUY,
                amount=Decimal("0.001"),
                client_order_id="sst-1-entry-0-abcd1234",
            )
        )

        for _, _, _, _, _, params in calls_named(fake, "create_order"):
            assert params["hedged"] is True, "ccxt derives positionSide from this"

    async def test_it_works_in_the_other_direction_too(self) -> None:
        adapter, fake = make_adapter(BingXAdapter, position_mode=PositionMode.HEDGE)
        fake.hedged = False

        await adapter.start()

        assert adapter.position_mode is PositionMode.ONEWAY
        assert adapter.position_mode_on_venue is PositionMode.ONEWAY

    async def test_agreement_records_nothing_to_correct(self) -> None:
        adapter, fake = make_adapter(BingXAdapter, position_mode=PositionMode.HEDGE)
        fake.hedged = True

        await adapter.start()

        assert adapter.position_mode is PositionMode.HEDGE
        assert adapter.position_mode_on_venue is None

    async def test_a_venue_that_will_not_answer_does_not_stop_the_adapter(self) -> None:
        """Degrades to the declared mode, which is where this started -- but it
        starts, because the other accounts may hold positions that need
        managing and a venue that will not answer a read is about to fail
        health anyway."""
        adapter, fake = make_adapter(BingXAdapter)

        async def refuse(symbol: str | None = None) -> dict[str, Any]:
            raise ccxt.ExchangeError("no")

        fake.fetch_position_mode = refuse  # type: ignore[method-assign]
        await adapter.start()

        assert adapter.position_mode is PositionMode.ONEWAY
        assert adapter.position_mode_on_venue is None

    async def test_the_mismatch_is_reported_on_a_healthy_account(self) -> None:
        """Trading works once the shape is right, so this is not unhealthy -- but
        hedge against one-way is not cosmetic: in one-way a short closes a long,
        and the owner is reading a row that says otherwise."""
        adapter, fake = make_adapter(BingXAdapter)
        fake.hedged = True
        await adapter.start()

        report = await adapter.health_check()

        assert report.ok
        assert "hedge" in report.detail
        assert "oneway" in report.detail


class TestTheRowFollowsTheVenue:
    """`AdapterPool` writes the correction down, and only once."""

    async def test_the_account_row_is_corrected_and_stops_complaining(self) -> None:
        from src.domain.enums import HealthStatus
        from src.runtime.adapters import AdapterPool

        adapter, fake = make_adapter(BingXAdapter)
        fake.hedged = True
        await adapter.start()
        assert adapter.position_mode_on_venue is PositionMode.HEDGE

        class Row:
            id = 1
            position_mode = PositionMode.ONEWAY
            health_status = HealthStatus.UNKNOWN

        row = Row()
        AdapterPool._correct_position_mode(row, adapter)  # type: ignore[arg-type]

        assert row.position_mode is PositionMode.HEDGE
        # And the health report stops repeating a disagreement that is settled.
        assert adapter.position_mode_on_venue is None
        assert adapter.declared_position_mode is PositionMode.HEDGE

    async def test_an_agreeing_row_is_left_alone(self) -> None:
        from src.domain.enums import HealthStatus
        from src.runtime.adapters import AdapterPool

        adapter, fake = make_adapter(BingXAdapter, position_mode=PositionMode.HEDGE)
        fake.hedged = True
        await adapter.start()

        class Row:
            id = 1
            position_mode = PositionMode.HEDGE
            health_status = HealthStatus.HEALTHY

        row = Row()
        AdapterPool._correct_position_mode(row, adapter)  # type: ignore[arg-type]

        assert row.position_mode is PositionMode.HEDGE


async def test_hedge_leverage_tries_both_sides_even_when_one_fails() -> None:
    """Half-applied leverage only shows up on the trade that loses.

    Leverage belongs to a position side, so hedge mode is two calls. Returning
    on the first failure left the long at the new value and the short at the
    old one -- silently, because the exception looked like "leverage was not
    set" rather than "leverage was set on one side".
    """
    adapter, fake = make_adapter(BingXAdapter, position_mode=PositionMode.HEDGE)
    fake.hedged = True
    await adapter.start()

    calls: list[str] = []
    original = fake.set_leverage

    async def flaky(leverage: int, symbol: str, params: dict) -> Any:
        calls.append(params["side"])
        if params["side"] == "LONG":
            raise ccxt.ExchangeError("the long side said no")
        return await original(leverage, symbol, params)

    fake.set_leverage = flaky  # type: ignore[method-assign]

    with pytest.raises(ExchangeError):
        await adapter.set_leverage(SYMBOL, 5)

    assert calls == ["LONG", "SHORT"], "the second side is attempted anyway"


class TestTheModeChangingUnderUs:
    """The mode is read at `start()`, and the owner can change it afterwards.

    From the venue's own app, with no reason to think a bot cares. From that
    moment every order is shaped for the wrong mode, and before this the
    process had no way to find out short of a restart.
    """

    async def test_a_position_side_rejection_makes_it_ask_again(self) -> None:
        adapter, fake = make_adapter(BingXAdapter)
        await adapter.start()
        assert adapter.position_mode is PositionMode.ONEWAY

        # The owner switched the account to hedge mode. The next order is
        # refused with BingX's own complaint.
        fake.hedged = True

        async def refuse(*args: Any, **kwargs: Any) -> Any:
            raise ccxt.ExchangeError(
                'bingx {"code":109400,"msg":"In the Hedge mode, the \'PositionSide\' field '
                'can only be set to LONG or SHORT.","data":{}}'
            )

        fake.create_order = refuse  # type: ignore[method-assign]

        with pytest.raises(ExchangeError):
            await adapter.place_entry(
                EntryRequest(
                    symbol=SYMBOL,
                    side=OrderSide.BUY,
                    amount=Decimal("0.001"),
                    client_order_id="sst-1-entry-0-abcd1234",
                )
            )

        assert adapter.position_mode is PositionMode.HEDGE, "the next order is shaped correctly"

    async def test_the_failed_order_is_not_retried(self) -> None:
        """A `create_order` that failed may still have reached the matching
        engine. Re-sending it is how one signal becomes two positions."""
        adapter, fake = make_adapter(BingXAdapter)
        await adapter.start()
        fake.hedged = True

        attempts = 0

        async def refuse(*args: Any, **kwargs: Any) -> Any:
            nonlocal attempts
            attempts += 1
            raise ccxt.ExchangeError('bingx {"code":109400,"msg":"PositionSide"}')

        fake.create_order = refuse  # type: ignore[method-assign]

        with pytest.raises(ExchangeError):
            await adapter.place_entry(
                EntryRequest(
                    symbol=SYMBOL,
                    side=OrderSide.BUY,
                    amount=Decimal("0.001"),
                    client_order_id="sst-1-entry-0-abcd1234",
                )
            )

        assert attempts == 1

    async def test_an_unrelated_failure_does_not_touch_the_mode(self) -> None:
        adapter, fake = make_adapter(BingXAdapter)
        await adapter.start()
        fake.hedged = True  # would change it, if anything asked

        async def refuse(*args: Any, **kwargs: Any) -> Any:
            raise ccxt.InsufficientFunds("not enough margin")

        fake.create_order = refuse  # type: ignore[method-assign]

        with pytest.raises(InsufficientFundsError):
            await adapter.place_entry(
                EntryRequest(
                    symbol=SYMBOL,
                    side=OrderSide.BUY,
                    amount=Decimal("0.001"),
                    client_order_id="sst-1-entry-0-abcd1234",
                )
            )

        assert adapter.position_mode is PositionMode.ONEWAY
