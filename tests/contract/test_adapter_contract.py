"""One suite, run against every adapter.

The port is only worth having if the implementations really are
interchangeable, and a Protocol is structural -- mypy checks the signatures (see
``src/exchanges/registry.py``) but nothing else checks the *behaviour*. This
does: the same assertions run against the paper simulator and against the BingX
adapter driving a ccxt-shaped stub, so an adapter that quietly stops echoing
back a client order id, or starts raising a ccxt exception, fails here rather
than in production.

Deliberately hermetic -- no network, no database, so it runs on every commit.
The real-money-shaped proof is a separate, explicit operator action:
``scripts/exchange_bracket_demo.py`` places a live order carrying its stop on
the BingX demo environment, shows it, and cancels it. A skipped test is not
coverage, so this suite does not pretend to cover that.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from decimal import Decimal

import pytest

from src.domain.enums import OrderPurpose, OrderSide, OrderType, PositionMode
from src.exchanges.bingx import BingXAdapter
from src.exchanges.errors import ExchangeError, InvalidOrderError, SymbolNotSupportedError
from src.exchanges.models import Balance, HealthReport, RoundDir, SymbolSpec
from src.exchanges.paper import PaperConfig, PaperExchangeAdapter, StaticMarketData
from src.exchanges.port import (
    BracketRequest,
    EntryRequest,
    ExchangeAdapter,
    ProtectiveRequest,
    StopSpec,
)
from tests.support.ccxt_stub import SYMBOL, make_adapter

pytestmark = pytest.mark.contract

PRICE = Decimal("72000")

#: The real BingX BTC rules. Both subjects use them, so a difference in the
#: results is a difference in the adapter rather than in the fixture.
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


@dataclass
class Subject:
    """One adapter under test, plus what is fair to expect of it."""

    name: str
    adapter: ExchangeAdapter
    #: The stub venue accepts orders but never fills them, so assertions about
    #: what happens *after* a fill belong to the paper subject only.
    simulates_fills: bool


@pytest.fixture(params=["paper", "bingx"])
async def subject(request: pytest.FixtureRequest) -> AsyncIterator[Subject]:
    if request.param == "paper":
        adapter: ExchangeAdapter = PaperExchangeAdapter(
            PaperConfig(
                account_id=1,
                starting_balance=Decimal(10_000),
                taker_fee_bps=Decimal(0),
                maker_fee_bps=Decimal(0),
                slippage_bps=Decimal(0),
            ),
            StaticMarketData({SYMBOL: BTC}, {SYMBOL: PRICE}),
        )
        simulates_fills = True
    else:
        adapter, _ = make_adapter(BingXAdapter)
        simulates_fills = False

    await adapter.start()
    try:
        yield Subject(name=request.param, adapter=adapter, simulates_fills=simulates_fills)
    finally:
        await adapter.close()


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
# Identity and capability
# ==========================================================================


async def test_an_adapter_can_hold_a_stop(subject: Subject) -> None:
    """The one thing every venue in this system must be able to do (ADR-004)."""
    assert subject.adapter.capabilities.can_hold_stop


async def test_an_adapter_names_itself_and_its_account(subject: Subject) -> None:
    assert subject.adapter.code
    assert subject.adapter.account_id == 1


async def test_an_adapter_can_say_which_position_mode_it_is_in(subject: Subject) -> None:
    """Read, never assumed. A hedge-mode account rejects every order this
    system places, with an error that points at the wrong thing."""
    assert await subject.adapter.fetch_position_mode() is PositionMode.ONEWAY


async def test_health_check_answers_without_raising(subject: Subject) -> None:
    report = await subject.adapter.health_check()

    assert isinstance(report, HealthReport)
    assert report.ok, report.detail
    assert report.settle_asset


# ==========================================================================
# Precision -- the layer everything else is measured in
# ==========================================================================


async def test_a_spec_describes_a_real_grid(subject: Subject) -> None:
    spec = subject.adapter.spec(SYMBOL)

    assert spec.tick_size > 0
    assert spec.step_size > 0
    assert isinstance(spec.tick_size, Decimal), "a float here would defeat the whole point"
    assert isinstance(spec.step_size, Decimal)


async def test_an_unknown_symbol_is_refused_by_name(subject: Subject) -> None:
    with pytest.raises(SymbolNotSupportedError):
        subject.adapter.spec("NOPE/USDT:USDT")


async def test_rounding_lands_on_the_grid(subject: Subject) -> None:
    spec = subject.adapter.spec(SYMBOL)
    price = subject.adapter.round_price(SYMBOL, Decimal("72286.07"), direction=RoundDir.NEAREST)
    amount = subject.adapter.round_amount(SYMBOL, Decimal("0.012345"), direction=RoundDir.DOWN)

    assert price % spec.tick_size == 0
    assert amount % spec.step_size == 0


async def test_rounding_moves_in_the_direction_it_is_told(subject: Subject) -> None:
    """Direction-aware rounding is what keeps a stop from widening."""
    raw = Decimal("72286.07")

    assert subject.adapter.round_price(SYMBOL, raw, direction=RoundDir.UP) >= raw
    assert subject.adapter.round_price(SYMBOL, raw, direction=RoundDir.DOWN) <= raw


async def test_an_order_below_the_venue_minimum_is_rejected_before_it_is_sent(
    subject: Subject,
) -> None:
    with pytest.raises(InvalidOrderError):
        subject.adapter.validate_order(SYMBOL, PRICE, Decimal("0.0000001"))


# ==========================================================================
# Reads
# ==========================================================================


async def test_a_balance_names_the_asset_it_is_denominated_in(subject: Subject) -> None:
    """Never assumed to be USDT: BingX demo settles in VST."""
    balance = await subject.adapter.fetch_balance()

    assert isinstance(balance, Balance)
    assert balance.settle_asset
    assert isinstance(balance.total, Decimal)
    assert balance.sizing_base >= 0


async def test_a_mark_price_is_a_positive_decimal(subject: Subject) -> None:
    price = await subject.adapter.mark_price(SYMBOL)

    assert isinstance(price, Decimal)
    assert price > 0


async def test_open_orders_can_always_be_listed(subject: Subject) -> None:
    assert list(await subject.adapter.fetch_open_orders(SYMBOL)) == []


async def test_an_order_we_never_placed_is_absent_rather_than_an_error(subject: Subject) -> None:
    """After an ambiguous timeout, "the venue never saw it" is the useful answer."""
    assert await subject.adapter.find_order_by_client_id(SYMBOL, "sst-9-entry-0-nope") is None


# ==========================================================================
# Writes
# ==========================================================================


async def test_an_entry_is_acknowledged_under_the_id_we_chose(subject: Subject) -> None:
    """The id is an input. It is the only handle we hold after a timeout."""
    ack = await subject.adapter.place_entry(entry())

    assert ack.client_order_id == "sst-1-entry-0-aaaa1111"
    assert ack.exchange_order_id, "the venue's own id must come back too"
    assert ack.symbol == SYMBOL
    assert ack.purpose is OrderPurpose.ENTRY


async def test_an_entry_carrying_a_stop_says_so(subject: Subject) -> None:
    """The protection watchdog reads this to decide whether a clock is running."""
    ack = await subject.adapter.place_entry(
        entry(stop_loss=StopSpec(trigger_price=Decimal("70000")))
    )

    assert ack.stop_attached


async def test_a_stop_entry_is_accepted_with_its_trigger(subject: Subject) -> None:
    """A "buy above market" entry must be a stop-entry, or it fills at the wrong price."""
    ack = await subject.adapter.place_entry(
        entry(order_type=OrderType.STOP_MARKET, trigger_price=Decimal("73000"))
    )

    assert ack.exchange_order_id


async def test_a_bracket_reports_a_result_for_every_leg(subject: Subject) -> None:
    await subject.adapter.place_entry(entry())

    request = BracketRequest(
        symbol=SYMBOL,
        legs=(
            protective(
                purpose=OrderPurpose.TP,
                trigger_price=Decimal("73000"),
                client_order_id="sst-1-tp-0-eeee5555",
            ),
            protective(),
        ),
    )
    ack = await subject.adapter.place_bracket(request)

    assert len(ack.placed) + len(ack.failed) == len(request.legs)
    assert ack.complete
    assert ack.stop_is_live
    assert ack.placed[0].purpose is OrderPurpose.SL, "the stop goes on first, everywhere"


async def test_cancelling_something_that_is_not_there_is_not_an_error(subject: Subject) -> None:
    """Cancellation is idempotent by intent: the caller wants it gone, and it is."""
    await subject.adapter.cancel_order(SYMBOL, client_order_id="sst-9-entry-0-nope")


async def test_an_entry_for_an_unlisted_symbol_raises_one_of_our_errors(subject: Subject) -> None:
    """No ccxt exception may cross this boundary, on any adapter."""
    with pytest.raises(ExchangeError):
        await subject.adapter.place_entry(
            entry(symbol="NOPE/USDT:USDT", client_order_id="sst-1-entry-9-zzzz9999")
        )


async def test_a_placed_order_can_be_found_again_by_our_own_id(subject: Subject) -> None:
    if not subject.simulates_fills:
        pytest.skip("the stub venue does not keep an order book")

    await subject.adapter.place_entry(entry())
    found = await subject.adapter.find_order_by_client_id(SYMBOL, "sst-1-entry-0-aaaa1111")

    assert found is not None
    assert found.client_order_id == "sst-1-entry-0-aaaa1111"
    assert isinstance(found.amount, Decimal)
