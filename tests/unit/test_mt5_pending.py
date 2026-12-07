"""A pending MT5 entry is acknowledged as pending, not filled.

The bridge's open result carries the pending order ticket and a volume, which
the first adapter read as a fill. The trade then waited for a position that did
not exist and the reconciler closed it. The request type is the fact that
decides this: a LIMIT/STOP request returns OPEN with zero filled.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.domain.enums import InstrumentKind, OrderSide, OrderStatus, OrderType
from src.exchanges.models import SymbolSpec
from src.exchanges.mt5 import Mt5Adapter
from src.exchanges.port import EntryRequest, StopSpec

pytestmark = pytest.mark.asyncio


def _spec() -> SymbolSpec:
    return SymbolSpec(
        symbol="EURUSD",
        exchange_symbol="EURUSD.",
        base="EUR",
        quote="USD",
        settle="USD",
        tick_size=Decimal("0.00001"),
        step_size=Decimal("0.01"),
        contract_size=Decimal("100000"),
        tick_value=Decimal("1"),
        instrument_kind=InstrumentKind.FOREX,
        pip_size=Decimal("0.0001"),
        min_qty=Decimal("0.01"),
        max_qty=Decimal("100"),
    )


async def test_a_limit_entry_stays_open_until_the_venue_fills_it() -> None:
    adapter = object.__new__(Mt5Adapter)
    adapter._specs = {"EURUSD": _spec()}

    async def fake_command(kind: str, payload: dict, **_kwargs: object):
        assert kind == "open"
        assert payload["order_type"] == "LIMIT"
        return "ok", {
            "ticket": 123,
            "order": 123,
            "price": "1.08",
            "filled_volume": "0.01",
            "status": "OK",
        }

    adapter._command = fake_command  # type: ignore[method-assign]
    ack = await adapter.place_entry(
        EntryRequest(
            symbol="EUR/USD:USDT",
            side=OrderSide.BUY,
            amount=Decimal("0.01"),
            client_order_id="sst-1-entry-1",
            order_type=OrderType.LIMIT,
            price=Decimal("1.08"),
            stop_loss=StopSpec(trigger_price=Decimal("1.079")),
        )
    )

    assert ack.status is OrderStatus.OPEN
    assert ack.filled == Decimal("0")
    assert ack.exchange_order_id == "123"
    assert ack.average is None
