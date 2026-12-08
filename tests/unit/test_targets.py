"""The earlier rungs of a one-TP venue are taken at market, once."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest

from src.domain.enums import ExitReason, LegKind, LegStatus, OrderPurpose, OrderStatus, Side
from src.trading.closer import CloseResult
from src.trading.targets import TargetManager


class _Read:
    def __init__(self, uow: _Uow) -> None:
        self._uow = uow

    async def __aenter__(self) -> _Uow:
        return self._uow

    async def __aexit__(self, *exc: object) -> None:
        return None


class _Uow:
    def __init__(self, trade, legs, orders) -> None:
        self.trade = trade
        self.legs = legs
        self._order_rows = orders
        self.trades = SimpleNamespace(
            get_active=self._active,
            legs=self._legs,
        )
        self.orders = SimpleNamespace(for_trade=self._orders)

    async def _active(self):
        return [self.trade]

    async def _legs(self, _trade_id: int):
        return self.legs

    async def _orders(self, _trade_id: int):
        return self._order_rows

    def read_only(self) -> _Read:
        return _Read(self)


class _Closer:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def close(self, trade_id: int, **kwargs):
        self.calls.append({"trade_id": trade_id, **kwargs})
        return CloseResult(
            trade_id=trade_id,
            requested_qty=kwargs["quantity"],
            accepted=True,
            client_order_id=f"close-{len(self.calls)}",
        )


def _trade(remaining: str = "0.03"):
    return SimpleNamespace(
        id=7,
        exchange_account_id=4,
        symbol="XAUUSD",
        side=Side.LONG,
        remaining_qty=Decimal(remaining),
    )


def _leg(index: int, target: str, qty: str = "0.01"):
    return SimpleNamespace(
        id=index,
        kind=LegKind.TP,
        leg_index=index,
        target_price=Decimal(target),
        planned_qty=Decimal(qty),
        status=LegStatus.ACTIVE,
    )


def _adapter(mark: str, *, multi: bool = False):
    return SimpleNamespace(
        capabilities=SimpleNamespace(multi_target_positions=multi),
        mark_price=lambda symbol: _price(mark),
    )


async def _price(value: str):
    return Decimal(value)


def _manager(uow: _Uow, adapter, closer: _Closer) -> TargetManager:
    return TargetManager(uow, SimpleNamespace(find=lambda _id: adapter), closer)


@pytest.mark.asyncio
async def test_the_earlier_rungs_are_closed_and_the_last_is_left_to_the_broker() -> None:
    closer = _Closer()
    uow = _Uow(_trade(), [_leg(1, "110"), _leg(2, "120"), _leg(3, "130")], [])
    manager = _manager(uow, _adapter("125"), closer)

    assert await manager.run_once() == 2
    assert [call["target_leg_id"] for call in closer.calls] == [1, 2]
    assert [call["quantity"] for call in closer.calls] == [Decimal("0.01"), Decimal("0.01")]
    assert closer.calls[0]["reason"] is ExitReason.TP


@pytest.mark.asyncio
async def test_a_rung_with_a_live_close_order_is_not_closed_again() -> None:
    closer = _Closer()
    live = SimpleNamespace(
        position_leg_id=1,
        purpose=OrderPurpose.TP,
        status=OrderStatus.OPEN,
    )
    uow = _Uow(_trade(), [_leg(1, "110"), _leg(2, "120"), _leg(3, "130")], [live])
    manager = _manager(uow, _adapter("125"), closer)

    assert await manager.run_once() == 1
    assert closer.calls[0]["target_leg_id"] == 2


@pytest.mark.asyncio
async def test_a_multi_target_venue_is_left_alone() -> None:
    closer = _Closer()
    uow = _Uow(_trade(), [_leg(1, "110"), _leg(2, "120")], [])
    manager = _manager(uow, _adapter("125", multi=True), closer)

    assert await manager.run_once() == 0
    assert closer.calls == []


@pytest.mark.asyncio
async def test_a_rung_not_yet_reached_is_not_taken() -> None:
    closer = _Closer()
    uow = _Uow(_trade(), [_leg(1, "130"), _leg(2, "140")], [])
    manager = _manager(uow, _adapter("125"), closer)

    assert await manager.run_once() == 0
    assert closer.calls == []
