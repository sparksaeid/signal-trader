"""Which numbers are prices, and which only look like them.

Every case is a real string from `corpus/*.jsonl`. The failing direction
matters more than the passing one: a number wrongly *accepted* as a price
becomes an order, while one wrongly rejected becomes a parse failure that the
LLM fallback or a human can still catch.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.parsing.normalize import normalize
from src.parsing.numbers import looks_like_price_line, prices_in, tokenize


def prices(raw: str) -> list[str]:
    return [str(p) for p in prices_in(normalize(raw))]


class TestNotPrices:
    @pytest.mark.parametrize(
        "raw",
        [
            "15min",
            "Time Frame : 15min",
            "اهرم 75",
            "Leverage : 15X",
            "Leverage10X",
            "15X",
            "10×",  # U+00D7, not the letter x
            "13 درصد از سرمایه",
            "10 تا 14 درصد سرمایه",
            "10 to 14 percent",
            "+43.28 %",
            "RR2",
            "1000RATS",
        ],
    )
    def test_rejected(self, raw: str) -> None:
        assert prices(raw) == []

    def test_multiplication_sign_is_a_multiplier_not_a_price(self) -> None:
        """``10×`` uses U+00D7. No ``[xX]`` character class catches it."""
        assert prices("10×") == []

    def test_ticker_starting_with_digits(self) -> None:
        """``1000RATS`` must not contribute an entry price of 1000."""
        assert prices("1000RATS") == []


class TestArePrices:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("0.30", ["0.30"]),
            ("0.0010700", ["0.0010700"]),
            ("0.04145✅", ["0.04145"]),
            ("Tp1:  0.60", ["0.60"]),
            (" SL :0.67", ["0.67"]),
            ("2.3263-2.1221", ["2.3263", "2.1221"]),
            ("0.07576-0.07949", ["0.07576", "0.07949"]),
        ],
    )
    def test_accepted(self, raw: str, expected: list[str]) -> None:
        assert prices(raw) == expected

    def test_stop_survives_a_parenthetical_percentage(self) -> None:
        """``Sl 90.24(1%)`` -- the corpus writes the risk beside the stop.

        A symmetric "role word within N characters" rule lets the ``%`` claim
        ``90.24``. The stop is then discarded as "not a price", the message
        still classifies as a signal because an ``Sl`` token is present, and the
        position opens **unprotected**. Hence the directional rule: a percent
        sign claims only the number immediately before it.
        """
        assert prices("Sl 90.24(1%)") == ["90.24"]

    def test_dash_separated_targets_both_survive(self) -> None:
        """A sign in the number pattern silently halves this target list."""
        assert prices("تارگت:\n2.3263-2.1221") == ["2.3263", "2.1221"]

    def test_thousands_separator(self) -> None:
        assert prices("قیمت 45,000") == ["45000"]

    def test_trailing_zeros_are_preserved(self) -> None:
        """``0.0010700`` is a tick-aligned price; its precision is information."""
        assert prices("0.0010700") == ["0.0010700"]


class TestTokens:
    def test_role_is_reported_not_just_dropped(self) -> None:
        token = next(t for t in tokenize(normalize("اهرم 25")) if t.value == Decimal(25))
        assert token.role == "leverage"
        assert not token.is_price_candidate

    def test_glued_unit_is_reported(self) -> None:
        token = next(iter(tokenize(normalize("15min"))))
        assert token.glued is not None

    def test_decimals_property(self) -> None:
        token = next(iter(tokenize("0.0010700")))
        assert token.decimals == 7


class TestPriceLine:
    @pytest.mark.parametrize("raw", ["0.30", "2.3263-2.1221", "0.0010700"])
    def test_bare_price_lines(self, raw: str) -> None:
        assert looks_like_price_line(normalize(raw))

    @pytest.mark.parametrize("raw", ["استاپ", "اهرم 25", "", "13 درصد از سرمایه"])
    def test_not_price_lines(self, raw: str) -> None:
        assert not looks_like_price_line(normalize(raw))
