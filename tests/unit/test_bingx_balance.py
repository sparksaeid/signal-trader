"""BingX's balance, read the way BingX means it.

Found on the client's demo account on 2026-09-13: with an entry order resting
and no position open, the dashboard's total balance fell from 99,262 VST to
91,469 -- the margin the order had reserved. ccxt's unified balance for BingX
swap puts ``availableMargin`` in both ``free`` and ``total`` and reports
``used`` as zero, so the reservation simply vanished from the account.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from src.exchanges.bingx import BingXAdapter

pytestmark = pytest.mark.unit


def _adapter() -> BingXAdapter:
    adapter = BingXAdapter.__new__(BingXAdapter)
    adapter._settle_asset = None
    return adapter


def _raw(**overrides: Any) -> dict[str, Any]:
    """The shape ccxt hands back, from the demo account while an order rested."""
    entry = {
        "asset": "VST",
        "balance": "99262.9816",
        "equity": "99262.9816",
        "unrealizedProfit": "0.0000",
        "availableMargin": "91469.7563",
        "usedMargin": "0.0000",
        "frozenMargin": "7793.2252",
    }
    entry.update(overrides)
    return {
        "info": {"data": [entry]},
        "VST": {"free": 91469.7563, "used": 0.0, "total": 91469.7563},
        "free": {"VST": 91469.7563},
        "used": {"VST": 0.0},
        "total": {"VST": 91469.7563},
    }


def test_a_resting_order_does_not_shrink_the_total() -> None:
    balance = _adapter()._to_balance(_raw())

    assert balance.settle_asset == "VST"
    assert balance.total == Decimal("99262.9816")
    assert balance.free == Decimal("91469.7563")
    assert balance.used == Decimal("7793.2252")
    assert balance.equity == Decimal("99262.9816")


def test_margin_held_by_a_position_counts_as_used_too() -> None:
    balance = _adapter()._to_balance(
        _raw(usedMargin="4000.0000", frozenMargin="0.0000", availableMargin="95262.9816")
    )
    assert balance.used == Decimal("4000.0000")
    assert balance.total == Decimal("99262.9816")


def test_a_payload_without_the_fields_falls_back_to_ccxt() -> None:
    """A venue response that does not carry BingX's own fields is not guessed at."""
    raw = _raw()
    raw["info"] = {"data": [{"asset": "VST"}]}
    balance = _adapter()._to_balance(raw)
    assert balance.total == Decimal("91469.7563")
    assert balance.free == Decimal("91469.7563")
