"""Canonical signal symbols resolve to the broker's own MT5 names.

The parser canonicalises every symbol into ccxt's crypto vocabulary
(``XAU/USD:USDT``). Aron reports ``XAUUSD``. Passing the canonical string
straight to the terminal asks for a symbol that does not exist, which is a
denial at the last moment instead of a trade.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.domain.enums import InstrumentKind
from src.exchanges.errors import SymbolNotSupportedError
from src.exchanges.models import SymbolSpec
from src.exchanges.mt5 import _broker_symbol, _resolve_symbol, _symbol_candidates


def _spec(name: str) -> SymbolSpec:
    return SymbolSpec(
        symbol=name,
        exchange_symbol=name,
        base=name[:3],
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


SPECS = {name: _spec(name) for name in ("EURUSD", "XAUUSD", "BTCUSDT", "US30", "NAS100", "EURUSDA")}


@pytest.mark.parametrize(
    ("canonical", "broker"),
    [
        ("EUR/USD:USDT", "EURUSD"),
        ("XAU/USD:USDT", "XAUUSD"),
        ("BTC/USDT:USDT", "BTCUSDT"),
        ("US30/USDT:USDT", "US30"),
        ("NAS100", "NAS100"),
    ],
)
def test_a_canonical_signal_finds_the_broker_symbol(canonical: str, broker: str) -> None:
    assert _resolve_symbol(SPECS, canonical) == broker


def test_a_suffixed_broker_symbol_is_matched_by_prefix() -> None:
    assert _resolve_symbol({"EURUSDA": _spec("EURUSDA")}, "EUR/USD:USDT") == "EURUSDA"


def test_a_bare_index_does_not_prefix_match_a_longer_instrument() -> None:
    """The live broker lists US30YTBond. but no US30 index; US30 must not
    become the 30-year bond and then fail "no price"."""
    with pytest.raises(SymbolNotSupportedError):
        _resolve_symbol({"US30YTBond": _spec("US30YTBond")}, "US30/USDT:USDT")


def test_the_exact_broker_name_survives_the_lookup() -> None:
    """Aron publishes `EURUSD.`; the terminal will not price the cleaned name."""
    broker = _spec("EURUSD")
    broker = SymbolSpec(
        symbol=broker.symbol,
        exchange_symbol="EURUSD.",
        base=broker.base,
        quote=broker.quote,
        settle=broker.settle,
        tick_size=broker.tick_size,
        step_size=broker.step_size,
        contract_size=broker.contract_size,
        tick_value=broker.tick_value,
        instrument_kind=broker.instrument_kind,
        pip_size=broker.pip_size,
        min_qty=broker.min_qty,
        max_qty=broker.max_qty,
    )
    assert _broker_symbol({"EURUSD": broker}, "EUR/USD:USDT") == "EURUSD."


def test_an_unknown_symbol_is_refused_with_every_candidate() -> None:
    with pytest.raises(SymbolNotSupportedError, match="GBPJPY"):
        _resolve_symbol(SPECS, "GBP/JPY:USDT")


def test_candidates_prefer_the_brokers_usd_name() -> None:
    """Aron lists XAUUSD. and XAUUSDT.; the gold feed is on the USD pair.

    The canonical string is ccxt's crypto spelling, not the broker's. Trying
    the cleaned exact form first picked the synthetic, whose first tick is
    zero, and a market entry was denied as "no entry price" on 2026-12-07.
    """
    assert _symbol_candidates("XAU/USD:USDT")[:2] == ("XAUUSD", "XAU")
    assert _symbol_candidates("XAU/USDT:USDT")[:2] == ("XAUUSD", "XAUUSDT")


def test_oil_signals_find_the_brokers_wti_name() -> None:
    """Aron lists WTI crude as WTIUSD.; the parser calls it USOIL."""
    specs = {"WTIUSD": _spec("WTIUSD")}
    assert _resolve_symbol(specs, "USOIL/USDT:USDT") == "WTIUSD"
    assert "WTIUSD" in _symbol_candidates("USOIL/USDT:USDT")


def test_index_signals_find_the_brokers_ndx_and_spx_names() -> None:
    """Aron lists NDXUSD. and SPXUSD., while signals say NAS100/NASDAQ/US500."""
    specs = {"NDXUSD": _spec("NDXUSD"), "SPXUSD": _spec("SPXUSD")}
    assert _resolve_symbol(specs, "NAS100/USDT:USDT") == "NDXUSD"
    assert _resolve_symbol(specs, "NASDAQ/USDT:USDT") == "NDXUSD"
    assert _resolve_symbol(specs, "US500/USDT:USDT") == "SPXUSD"
    assert "NDXUSD" in _symbol_candidates("NAS100/USDT:USDT")


def test_the_broker_stops_level_becomes_a_minimum_entry_distance() -> None:
    from src.exchanges.mt5 import _spec_from_ea

    spec = _spec_from_ea(
        {
            "symbol": "GBPUSD.",
            "point": "0.00001",
            "tick_size": "0.00001",
            "digits": 5,
            "contract_size": "100000",
            "tick_value": "1",
            "volume_step": "0.01",
            "volume_min": "0.01",
            "stops_level": 10,
        },
        "GBPUSD.",
        "USD",
    )
    assert spec.min_stop_distance == Decimal("0.0001")


def test_a_zero_tick_value_falls_back_for_a_usd_quote() -> None:
    """The live terminal reported XAUUSD tick_value 0; sizing then died as
    invalid_stop although the stop was on the right side. For a USD quote the
    value is contract_size * tick.
    """
    from src.exchanges.mt5 import _spec_from_ea

    spec = _spec_from_ea(
        {
            "symbol": "XAUUSD.",
            "tick_size": "0.01",
            "digits": 2,
            "contract_size": "100",
            "tick_value": "0",
            "volume_step": "0.01",
            "volume_min": "0.01",
        },
        "XAUUSD.",
        "USD",
    )
    assert spec.tick_value == Decimal("1.0")


def test_a_disabled_symbol_is_not_resolved() -> None:
    from dataclasses import replace

    disabled = replace(_spec("USDCAD"), is_active=False)
    with pytest.raises(SymbolNotSupportedError):
        _resolve_symbol({"USDCAD": disabled}, "USDCAD/USDT:USDT")


def test_a_disabled_trade_mode_is_inactive() -> None:
    from src.exchanges.mt5 import _spec_from_ea

    spec = _spec_from_ea(
        {
            "symbol": "USDCAD.",
            "tick_size": "0.00001",
            "digits": 5,
            "contract_size": "100000",
            "tick_value": "1",
            "volume_step": "0.01",
            "volume_min": "0.01",
            "trade_mode": 0,
        },
        "USDCAD.",
        "USD",
    )
    assert spec.is_active is False
