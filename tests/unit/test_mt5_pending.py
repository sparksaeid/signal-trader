"""A pending MT5 entry is acknowledged as pending, not filled.

The bridge's open result carries the pending order ticket and a volume, which
the first adapter read as a fill. The trade then waited for a position that did
not exist and the reconciler closed it. The request type is the fact that
decides this: a LIMIT/STOP request returns OPEN with zero filled.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import pytest

from src.domain.enums import InstrumentKind, OrderSide, OrderStatus, OrderType
from src.exchanges.errors import NoMarketPriceError
from src.exchanges.models import SymbolSpec
from src.exchanges.mt5 import (
    Mt5Adapter,
    _order_snapshot,
    _position_snapshot,
    _resolve_symbol,
    _symbol_candidates,
)
from src.exchanges.port import EntryRequest, StopSpec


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


@pytest.mark.asyncio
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


@pytest.mark.asyncio
async def test_fetch_order_reads_a_resting_order_from_sync_account() -> None:
    adapter = object.__new__(Mt5Adapter)
    adapter._specs = {"EURUSD": _spec()}
    adapter._settings = SimpleNamespace(mt5_command_timeout_seconds=30)

    async def fake_command(kind: str, payload: dict, **_kwargs: object):
        assert kind == "sync_account"
        return "ok", {
            "orders": [
                {
                    "ticket": 123,
                    "symbol": "EURUSD.",
                    "type": "BUY",
                    "order_type": "LIMIT",
                    "volume": "0.01",
                    "price_open": "1.07",
                }
            ],
            "positions": [],
        }

    adapter._command = fake_command  # type: ignore[method-assign]
    snapshot = await adapter.fetch_order(
        "EURUSD", client_order_id="sst-1-entry-1", exchange_order_id="123"
    )

    assert snapshot.status is OrderStatus.OPEN
    assert snapshot.filled == Decimal("0")
    assert snapshot.price == Decimal("1.07")


def test_a_resting_order_snapshot_is_open_with_zero_filled() -> None:
    snapshot = _order_snapshot(
        {
            "ticket": 123,
            "symbol": "EURUSD.",
            "type": "BUY",
            "order_type": "LIMIT",
            "volume": "0.01",
            "price_open": "1.07",
        },
        client_order_id="sst-1-entry-1",
    )
    assert snapshot.status is OrderStatus.OPEN
    assert snapshot.filled == Decimal("0")
    assert snapshot.symbol == "EURUSD"


def test_a_filled_order_snapshot_is_a_position_with_its_volume() -> None:
    snapshot = _position_snapshot(
        {
            "ticket": 123,
            "symbol": "EURUSD.",
            "type": "BUY",
            "volume": "0.01",
            "price_open": "1.08",
        },
        client_order_id="sst-1-entry-1",
    )
    assert snapshot.status is OrderStatus.FILLED
    assert snapshot.filled == Decimal("0.01")
    assert snapshot.average == Decimal("1.08")


def test_a_usdt_quote_prefers_the_brokers_usd_symbol() -> None:
    """Aron lists both XAUUSD. and XAUUSDT.; only the first has a gold feed.

    The canonical signal is ccxt's ``XAU/USDT:USDT``. Trying the cleaned exact
    form first picked the synthetic, whose first tick is zero, and a market
    entry then denied as "no entry price" on 2026-12-07.
    """
    assert _symbol_candidates("XAU/USDT:USDT")[:2] == ("XAUUSD", "XAUUSDT")

    metal = replace(
        _spec(),
        symbol="XAUUSD",
        exchange_symbol="XAUUSD.",
        base="XAU",
        quote="USD",
        instrument_kind=InstrumentKind.METAL,
        pip_size=Decimal("0.01"),
    )
    synthetic = replace(metal, symbol="XAUUSDT", exchange_symbol="XAUUSDT.")
    specs = {"XAUUSD": metal, "XAUUSDT": synthetic}
    assert _resolve_symbol(specs, "XAU/USDT:USDT") == "XAUUSD"


@pytest.mark.asyncio
async def test_a_zero_price_is_not_a_market_price() -> None:
    """A just-selected symbol answers (0, 0, 0) before its feed starts."""
    adapter = object.__new__(Mt5Adapter)
    adapter._specs = {"EURUSD": _spec()}
    adapter._settings = SimpleNamespace(mt5_command_timeout_seconds=30)

    async def fake_command(kind: str, payload: dict, **_kwargs: object):
        assert kind == "ping"
        return "ok", {"price": "0.0"}

    adapter._command = fake_command  # type: ignore[method-assign]

    with pytest.raises(NoMarketPriceError, match="no positive price"):
        await adapter.mark_price("EUR/USD:USDT")


@pytest.mark.asyncio
async def test_a_null_price_keeps_the_worker_diagnostic_reason() -> None:
    adapter = object.__new__(Mt5Adapter)
    adapter._specs = {"EURUSD": _spec()}
    adapter._settings = SimpleNamespace(mt5_command_timeout_seconds=30)

    async def fake_command(kind: str, payload: dict, **_kwargs: object):
        assert kind == "ping"
        return "ok", {"price": None, "message": "symbol_missing", "result": {}}

    adapter._command = fake_command  # type: ignore[method-assign]

    with pytest.raises(NoMarketPriceError, match="no live price") as raised:
        await adapter.mark_price("EUR/USD:USDT")
    assert raised.value.context["reason"] == "symbol_missing"
