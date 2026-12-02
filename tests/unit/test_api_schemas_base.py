"""The wire types, and the one property they exist for.

Money in this system has been a ``Decimal`` since phase 1. The boundary is the
last place it could quietly stop being one, and JSON is exactly the kind of place
where that happens without anybody noticing: ``JSON.parse("0.1")`` in the Mini
App is an IEEE double, and a price that has been through a double is a price that
has been changed.

So the property under test is round-tripping, not formatting: for any Decimal the
database can hold, ``Decimal(to_wire(d)) == d``.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest
from pydantic import ValidationError

from src.api.schemas.base import Amount, ApiRequest, ApiResponse, Page, Timestamp, to_wire

pytestmark = pytest.mark.unit


class Sample(ApiResponse):
    price: Amount
    at: Timestamp


class Sent(ApiRequest):
    price: Amount


# ---------------------------------------------------------------------------
# to_wire
# ---------------------------------------------------------------------------

#: The shapes a NUMERIC(38, 20) column and a venue's tick grid actually produce.
ROUND_TRIP = [
    Decimal("0"),
    Decimal("1"),
    Decimal("-1"),
    Decimal("68412.5"),
    # Twenty trailing zeros: what a stop of 110000 looks like coming out of the
    # column it was stored in.
    Decimal("110000.00000000000000000000"),
    # Scientific notation: what ``normalize()`` would turn 70000 into, and the
    # trap the display formatter documents.
    Decimal("7E+4"),
    Decimal("0.00000012"),
    Decimal("-0.00000012"),
    Decimal("0.1"),
    Decimal("12345678901234567890.12345678901234567890"),
    Decimal("-0.00"),
]


@pytest.mark.parametrize("value", ROUND_TRIP, ids=str)
def test_the_wire_form_parses_back_to_the_same_decimal(value: Decimal) -> None:
    assert Decimal(to_wire(value)) == value


@pytest.mark.parametrize("value", ROUND_TRIP, ids=str)
def test_the_wire_form_never_uses_exponent_notation(value: Decimal) -> None:
    """A client parsing ``7E+4`` with a naive regex gets 7."""
    assert "e" not in to_wire(value).lower()


def test_trailing_zeros_are_dropped_because_they_say_nothing() -> None:
    assert to_wire(Decimal("110000.00000000000000000000")) == "110000"
    assert to_wire(Decimal("1.10")) == "1.1"


def test_negative_zero_is_just_zero() -> None:
    """``-0`` is a rendering accident, never a fact about money."""
    assert to_wire(Decimal("-0.00")) == "0"
    assert to_wire(Decimal("-0")) == "0"


@pytest.mark.parametrize("value", [Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity")])
def test_a_non_finite_decimal_is_refused_rather_than_serialised(value: Decimal) -> None:
    with pytest.raises(ValueError, match="non-finite"):
        to_wire(value)


# ---------------------------------------------------------------------------
# Amount
# ---------------------------------------------------------------------------


def test_an_amount_serialises_as_a_string() -> None:
    dumped = Sample(price=Decimal("68412.50"), at=dt.datetime.now(dt.UTC)).model_dump(mode="json")
    assert dumped["price"] == "68412.5"
    assert isinstance(dumped["price"], str)


def test_a_json_number_is_refused_with_an_instruction() -> None:
    """The error has to say what to send, or it costs somebody an hour."""
    with pytest.raises(ValidationError) as caught:
        Sent.model_validate({"price": 0.1})
    assert "strings" in str(caught.value)


def test_a_string_a_decimal_and_an_int_are_all_accepted() -> None:
    assert Sent.model_validate({"price": "0.1"}).price == Decimal("0.1")
    assert Sent.model_validate({"price": Decimal("0.1")}).price == Decimal("0.1")
    assert Sent.model_validate({"price": 5}).price == Decimal(5)


@pytest.mark.parametrize("value", ["", "  ", "abc", "1,5", "NaN", "Infinity", True, None, []])
def test_nonsense_is_refused(value: object) -> None:
    with pytest.raises(ValidationError):
        Sent.model_validate({"price": value})


def test_the_json_schema_advertises_a_string_not_a_number() -> None:
    """The generated client is built from this; if it says number, so does zod."""
    schema = Sent.model_json_schema()["properties"]["price"]
    assert schema["type"] == "string"


# ---------------------------------------------------------------------------
# Timestamp
# ---------------------------------------------------------------------------


def test_a_naive_datetime_is_refused() -> None:
    with pytest.raises(ValidationError, match="timezone"):
        Sample.model_validate({"price": "1", "at": "2026-08-29T12:00:00"})


def test_an_offset_datetime_is_normalised_to_utc() -> None:
    tehran = dt.timezone(dt.timedelta(hours=3, minutes=30))
    sample = Sample.model_validate(
        {"price": "1", "at": dt.datetime(2026, 8, 29, 12, 0, tzinfo=tehran)}
    )
    assert sample.at.tzinfo is dt.UTC
    assert sample.at.hour == 8 and sample.at.minute == 30


# ---------------------------------------------------------------------------
# Model bases
# ---------------------------------------------------------------------------


def test_a_request_refuses_an_unknown_field() -> None:
    """A silently ignored typo is a setting the owner believes they changed."""
    with pytest.raises(ValidationError):
        Sent.model_validate({"price": "1", "pirce": "2"})


def test_a_response_is_frozen() -> None:
    sample = Sample(price=Decimal(1), at=dt.datetime.now(dt.UTC))
    with pytest.raises(ValidationError):
        sample.price = Decimal(2)  # type: ignore[misc]


def test_an_empty_page_and_a_last_page_are_distinguishable() -> None:
    """A filter can empty a window while pages remain; that is not the end."""
    more = Page[Sample](items=(), next_cursor="abc")
    last = Page[Sample](items=(), next_cursor=None)
    assert more.next_cursor and last.next_cursor is None
