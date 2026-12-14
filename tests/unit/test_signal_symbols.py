"""The symbol a card shows, in the venue's own spelling.

The signals tab used to render the internal ccxt symbol everywhere, so a broker
signal read ``XAU/USDT:USDT``. The API resolves the routed venue's spelling and
the card prefers it; these pin the two conversions.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.api.routers.signals import _display_broker, _display_pair, _display_symbol
from src.domain.enums import VenueKind

pytestmark = pytest.mark.unit


def test_a_broker_pair_drops_the_stablecoin_suffix() -> None:
    assert _display_broker("XAU/USDT:USDT") == "XAUUSD"
    assert _display_broker("EUR/USDT:USDT") == "EURUSD"


def test_a_broker_pair_uses_the_brokers_instrument_name() -> None:
    assert _display_broker("USOIL/USDT:USDT") == "WTIUSD"
    assert _display_broker("US30/USDT:USDT") == "US30"


def test_a_pair_keeps_its_quote_without_the_settle_suffix() -> None:
    assert _display_pair("BTC/USDT:USDT") == "BTC/USDT"
    assert _display_pair("ETH/USDC:USDC") == "ETH/USDC"


def test_a_backslashless_symbol_is_left_alone() -> None:
    assert _display_broker("XAUUSD") == "XAUUSD"
    assert _display_pair(None) is None


def _mt5_trade(symbol: str, exchange_symbol: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        exchange_account_id=9,
        symbol=symbol,
        exchange_symbol=exchange_symbol,
    )


def test_a_resolved_broker_trade_keeps_the_broker_name() -> None:
    signal = SimpleNamespace(symbol_canonical="XAU/USDT:USDT", symbol_raw="XAU")
    raw = SimpleNamespace(channel_id=1)
    trade = _mt5_trade("XAUUSD", "XAUUSD.")
    assert _display_symbol(signal, raw, [trade], {9: VenueKind.MT5}, {}) == "XAUUSD"


def test_a_denied_broker_trade_reads_the_broker_name() -> None:
    """A denied trade never reached the venue, but the route is still MT5."""
    signal = SimpleNamespace(symbol_canonical="XAU/USDT:USDT", symbol_raw="XAU")
    raw = SimpleNamespace(channel_id=1)
    trade = _mt5_trade("XAU/USDT:USDT")
    assert _display_symbol(signal, raw, [trade], {9: VenueKind.MT5}, {}) == "XAUUSD"


def test_a_denied_oil_trade_reads_the_brokers_wti_name() -> None:
    signal = SimpleNamespace(symbol_canonical="USOIL/USDT:USDT", symbol_raw="USOIL")
    raw = SimpleNamespace(channel_id=1)
    trade = _mt5_trade("USOIL/USDT:USDT")
    assert _display_symbol(signal, raw, [trade], {9: VenueKind.MT5}, {}) == "WTIUSD"
