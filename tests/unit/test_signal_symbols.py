"""The symbol a card shows, in the venue's own spelling.

The signals tab used to render the internal ccxt symbol everywhere, so a broker
signal read ``XAU/USDT:USDT``. The API resolves the routed venue's spelling and
the card prefers it; these pin the two conversions.
"""

from __future__ import annotations

import pytest

from src.api.routers.signals import _display_broker, _display_pair

pytestmark = pytest.mark.unit


def test_a_broker_pair_drops_the_stablecoin_suffix() -> None:
    assert _display_broker("XAU/USDT:USDT") == "XAUUSD"
    assert _display_broker("EUR/USDT:USDT") == "EURUSD"


def test_a_pair_keeps_its_quote_without_the_settle_suffix() -> None:
    assert _display_pair("BTC/USDT:USDT") == "BTC/USDT"
    assert _display_pair("ETH/USDC:USDC") == "ETH/USDC"


def test_a_backslashless_symbol_is_left_alone() -> None:
    assert _display_broker("XAUUSD") == "XAUUSD"
    assert _display_pair(None) is None
