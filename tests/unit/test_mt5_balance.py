"""A funded MT5 account is not "no balance" because equity is zero."""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.exchanges.mt5 import _balance_from_snapshot

pytestmark = pytest.mark.unit


def test_a_funded_account_with_zero_equity_uses_its_balance() -> None:
    """The real Aron account read balance 10.66 and equity 0, and every signal
    was denied ``no_balance`` (trades 146/147). The balance is the settled cash.
    """
    balance = _balance_from_snapshot(
        {
            "balance": "10.66",
            "equity": "0",
            "margin_free": "0",
            "margin_used": "0",
            "currency": "USD",
            "positions": [],
        },
        "USD",
    )

    assert balance.total == Decimal("10.66")
    assert balance.equity == Decimal("10.66")
    assert balance.free == Decimal("10.66")
    assert balance.used == Decimal("0")


def test_an_account_with_positions_keeps_the_venues_zero_equity() -> None:
    """A zero equity with an open position is not a reporting glitch we may hide."""
    balance = _balance_from_snapshot(
        {
            "balance": "10.66",
            "equity": "0",
            "margin_free": "0",
            "margin_used": "5",
            "currency": "USD",
            "positions": [{"ticket": 1}],
        },
        "USD",
    )

    assert balance.equity == Decimal("0")
    assert balance.free == Decimal("0")
