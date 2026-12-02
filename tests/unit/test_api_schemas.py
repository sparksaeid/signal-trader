"""Bounds and wire formats that the schemas, not the handlers, are meant to hold.

A rule enforced in a handler is a rule the OpenAPI document does not know about
and the next handler has to remember. These are the ones that live in the
schema, tested where they live.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from src.api.schemas.trading import CloseRequest, StopRequest

pytestmark = pytest.mark.unit


class TestClosePercentage:
    def test_a_sane_percentage_is_accepted(self) -> None:
        assert CloseRequest(percent="50").percent == Decimal(50)

    @pytest.mark.parametrize("value", ["0", "-10", "150", "100.1"])
    def test_it_refuses_anything_outside_nought_to_a_hundred(self, value: str) -> None:
        with pytest.raises(ValidationError):
            CloseRequest(percent=value)

    def test_a_hundred_is_allowed(self) -> None:
        """ "Close all of it" is the most common press this button gets."""
        assert CloseRequest(percent="100").percent == Decimal(100)

    def test_a_json_number_is_refused_with_an_explanation(self) -> None:
        """Money crosses this boundary as a string. A JSON number is a float in
        every client that will parse it, and accepting one would hide that the
        precision was already lost before the request was sent."""
        with pytest.raises(ValidationError) as caught:
            CloseRequest(percent=50.5)
        assert "strings" in str(caught.value)


class TestStopRequest:
    def test_break_even_needs_no_price(self) -> None:
        """The server knows the average entry; a client computing it would be
        computing from a number that a partial fill has already changed."""
        assert StopRequest(break_even=True).price is None

    def test_a_misspelled_field_is_refused_rather_than_ignored(self) -> None:
        """A setting the owner believes they changed and did not is worse than
        a 422 naming the key."""
        with pytest.raises(ValidationError):
            StopRequest(brake_even=True)
