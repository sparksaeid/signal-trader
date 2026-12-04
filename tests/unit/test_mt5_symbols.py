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
from src.exchanges.mt5 import _resolve_symbol, _symbol_candidates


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


def test_an_unknown_symbol_is_refused_with_every_candidate() -> None:
    with pytest.raises(SymbolNotSupportedError, match="GBPJPY"):
        _resolve_symbol(SPECS, "GBP/JPY:USDT")


def test_candidates_keep_the_canonical_form_first() -> None:
    assert _symbol_candidates("XAU/USD:USDT")[:2] == ("XAUUSDUSDT", "XAUUSD")
