"""The request shapes the adapters accept.

These validate at construction rather than at submission. A malformed order
should fail in the executor's own transaction -- before a `client_order_id` is
committed and before a packet leaves the process -- not as a venue rejection
that has to be told apart from a real one.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.domain.enums import OrderPurpose, OrderSide, OrderStatus, OrderType
from src.exchanges.errors import InvalidOrderError
from src.exchanges.port import (
    AmendStopRequest,
    BracketAck,
    BracketRequest,
    EntryRequest,
    LegFailure,
    OrderAck,
    ProtectiveRequest,
    StopSpec,
    TriggerBy,
    is_ours,
    make_client_order_id,
)

pytestmark = pytest.mark.unit


def entry(**overrides: object) -> EntryRequest:
    kwargs: dict[str, object] = {
        "symbol": "BTC/USDT:USDT",
        "side": OrderSide.BUY,
        "amount": Decimal("0.001"),
        "client_order_id": "sst-1-entry-0-abcd1234",
    }
    kwargs.update(overrides)
    return EntryRequest(**kwargs)  # type: ignore[arg-type]


def protective(**overrides: object) -> ProtectiveRequest:
    kwargs: dict[str, object] = {
        "symbol": "BTC/USDT:USDT",
        "side": OrderSide.SELL,
        "amount": Decimal("0.001"),
        "client_order_id": "sst-1-sl-0-abcd1234",
        "purpose": OrderPurpose.SL,
        "trigger_price": Decimal("70000"),
    }
    kwargs.update(overrides)
    return ProtectiveRequest(**kwargs)  # type: ignore[arg-type]


# -- client order ids ------------------------------------------------------


def test_a_client_order_id_stays_within_the_venue_limit() -> None:
    """BingX caps the field at 40 characters, and a truncated id is unrecoverable."""
    order_id = make_client_order_id(
        trade_id=999_999_999, purpose=OrderPurpose.TP, leg=10, nonce="a1b2c3d4"
    )
    assert len(order_id) <= 40
    assert order_id.startswith("sst-")


def test_an_id_that_would_be_truncated_raises_instead() -> None:
    with pytest.raises(ValueError, match="too long"):
        make_client_order_id(trade_id=1, purpose=OrderPurpose.ENTRY, leg=0, nonce="x" * 40)


def test_the_reconciler_can_tell_our_orders_from_the_owners() -> None:
    """It cancels orphans; cancelling a hand-placed order would be theft of intent."""
    assert is_ours("sst-1-entry-0-abcd1234")
    assert not is_ours("1893827462817364")
    assert not is_ours("sstsomethingelse")
    assert not is_ours(None)


# -- entry -----------------------------------------------------------------


def test_a_limit_entry_without_a_price_is_rejected() -> None:
    with pytest.raises(InvalidOrderError, match="needs a price"):
        entry(order_type=OrderType.LIMIT)


def test_a_stop_entry_without_a_trigger_is_rejected() -> None:
    """A "buy above market" entry is a stop-entry; without a trigger it is nothing."""
    with pytest.raises(InvalidOrderError, match="needs a trigger price"):
        entry(order_type=OrderType.STOP_MARKET)


def test_a_zero_or_negative_amount_never_reaches_a_venue() -> None:
    for amount in (Decimal(0), Decimal("-0.001")):
        with pytest.raises(InvalidOrderError, match="must be positive"):
            entry(amount=amount)


def test_an_entry_reports_whether_it_carries_its_own_protection() -> None:
    """The watchdog reads this to decide whether a clock is running."""
    assert not entry().carries_protection
    assert entry(stop_loss=StopSpec(trigger_price=Decimal("70000"))).carries_protection


def test_a_stop_watches_the_mark_price_by_default() -> None:
    """A stop on the last-traded price gets picked off by a wick."""
    assert StopSpec(trigger_price=Decimal("70000")).trigger_by is TriggerBy.MARK


def test_a_stop_with_no_limit_price_means_market_on_trigger() -> None:
    """A stop-limit that does not fill is not a stop."""
    assert StopSpec(trigger_price=Decimal("70000")).limit_price is None


def test_a_stop_trigger_must_be_a_real_price() -> None:
    with pytest.raises(InvalidOrderError, match="must be positive"):
        StopSpec(trigger_price=Decimal(0))


# -- protective legs -------------------------------------------------------


def test_a_protective_order_is_always_reduce_only() -> None:
    """Not a default -- a property, so no call site can turn it off.

    A take-profit that is not reduce-only doubles the position instead of
    closing it.
    """
    assert protective().reduce_only
    assert protective(purpose=OrderPurpose.TP).reduce_only

    with pytest.raises(TypeError):
        ProtectiveRequest(  # type: ignore[call-arg]
            symbol="BTC/USDT:USDT",
            side=OrderSide.SELL,
            amount=Decimal("0.001"),
            client_order_id="sst-1-sl-0-abcd1234",
            purpose=OrderPurpose.SL,
            trigger_price=Decimal("70000"),
            reduce_only=False,
        )


def test_only_a_take_profit_or_a_stop_is_a_protective_order() -> None:
    with pytest.raises(InvalidOrderError, match="TP or SL"):
        protective(purpose=OrderPurpose.ENTRY)


# -- brackets --------------------------------------------------------------


def test_a_bracket_needs_at_least_one_leg() -> None:
    with pytest.raises(InvalidOrderError, match="at least one leg"):
        BracketRequest(symbol="BTC/USDT:USDT", legs=())


def test_a_bracket_cannot_mix_symbols() -> None:
    """A copy-paste in the ladder builder would otherwise protect the wrong market."""
    with pytest.raises(InvalidOrderError, match="same symbol"):
        BracketRequest(
            symbol="BTC/USDT:USDT",
            legs=(protective(), protective(symbol="ETH/USDT:USDT")),
        )


def test_a_bracket_separates_its_stop_from_its_targets() -> None:
    request = BracketRequest(
        symbol="BTC/USDT:USDT",
        legs=(
            protective(purpose=OrderPurpose.TP, trigger_price=Decimal("80000")),
            protective(purpose=OrderPurpose.SL),
        ),
    )
    assert len(request.stop_legs) == 1
    assert request.stop_legs[0].purpose is OrderPurpose.SL


def test_a_failed_take_profit_and_a_failed_stop_are_not_the_same_event() -> None:
    """One is a disappointment; the other is an emergency."""
    tp_ack = OrderAck(
        client_order_id="sst-1-tp-0-abcd1234",
        exchange_order_id="1",
        symbol="BTC/USDT:USDT",
        status=OrderStatus.OPEN,
        purpose=OrderPurpose.TP,
    )
    sl_ack = OrderAck(
        client_order_id="sst-1-sl-0-abcd1234",
        exchange_order_id="2",
        symbol="BTC/USDT:USDT",
        status=OrderStatus.OPEN,
        purpose=OrderPurpose.SL,
    )
    failure = LegFailure(
        client_order_id="sst-1-tp-1-abcd1234", purpose=OrderPurpose.TP, reason="min notional"
    )

    lost_a_target = BracketAck(placed=(tp_ack, sl_ack), failed=(failure,))
    assert not lost_a_target.complete
    assert lost_a_target.stop_is_live

    lost_the_stop = BracketAck(placed=(tp_ack,), failed=(failure,))
    assert not lost_the_stop.stop_is_live


# -- amending --------------------------------------------------------------


def test_amending_a_stop_carries_the_order_it_replaces() -> None:
    """So the adapter can place first and cancel second, never the reverse."""
    request = AmendStopRequest(
        replacement=protective(client_order_id="sst-1-sl-1-efgh5678"),
        previous_client_order_id="sst-1-sl-0-abcd1234",
        previous_exchange_order_id="1893827462817364",
    )
    assert request.replacement.client_order_id != request.previous_client_order_id
