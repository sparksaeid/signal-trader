"""Symbol normalisation.

The awkward cases are real ones. Persian-language channels routinely carry
Arabic-Indic digits and zero-width non-joiners, and both are invisible in a diff
-- a symbol that looks identical on screen but fails to match is exactly the kind
of bug that gets blamed on the exchange.
"""

from __future__ import annotations

import pytest

from src.exchanges.symbols import base_of, clean, normalize_digits, quote_of, to_canonical

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "raw",
    [
        "BTC",
        "btc",
        "BTCUSDT",
        "BTC/USDT",
        "BTC-USDT",
        "BTC_USDT",
        "#BTC",
        "$BTCUSDT",
        "  BTC/USDT  ",
        "BTCUSDT.P",
        "BTC-USDT PERP",
        "BTCUSDT PERPETUAL",
        "BTC/USDT SWAP",
        "BTCUSDT-FUTURES",
        "**BTC**",
        "bitcoin",
        "XBTUSDT",
    ],
)
def test_every_spelling_of_bitcoin_reaches_the_same_market(raw: str) -> None:
    assert to_canonical(raw) == "BTC/USDT:USDT"


def test_persian_digits_are_folded() -> None:
    assert normalize_digits("۱۲۳۴۵") == "12345"
    assert normalize_digits("٤٥٦") == "456"


def test_a_zero_width_non_joiner_does_not_break_a_symbol() -> None:
    """Invisible in the message and invisible in the diff, but it breaks equality."""
    assert to_canonical("BTC‌USDT") == "BTC/USDT:USDT"


def test_a_ticker_containing_digits_survives() -> None:
    assert to_canonical("1INCHUSDT") == "1INCH/USDT:USDT"
    assert to_canonical("1inch") == "1INCH/USDT:USDT"


def test_the_longest_quote_wins() -> None:
    """USDT must not be read as a USD market with a stray T."""
    assert to_canonical("BTCUSDT") == "BTC/USDT:USDT"
    assert to_canonical("BTCUSDC") == "BTC/USDC:USDT"
    assert quote_of(to_canonical("BTCUSD") or "") == "USD"


def test_a_bare_ticker_assumes_usdt() -> None:
    assert to_canonical("SOL") == "SOL/USDT:USDT"


@pytest.mark.parametrize("raw", ["", "   ", "#", "$$$", "!!", "/"])
def test_nonsense_returns_none_rather_than_a_broken_symbol(raw: str) -> None:
    """A symbol we cannot read must be a rejection, not a guess.

    Guessing here means trading the wrong market.
    """
    assert to_canonical(raw) is None


def test_accessors() -> None:
    canonical = to_canonical("ETHUSDT")
    assert canonical == "ETH/USDT:USDT"
    assert base_of(canonical) == "ETH"
    assert quote_of(canonical) == "USDT"


def test_clean_strips_decoration_without_touching_the_ticker() -> None:
    assert clean("  #btc-usdt perp ") == "BTC-USDT"


def test_normalisation_is_idempotent() -> None:
    """Feeding a canonical symbol back in must not mangle it.

    Reparsing happens: a stored symbol goes through the same path on a re-run.
    """
    once = to_canonical("btcusdt")
    assert once is not None
    assert to_canonical(once) == once
