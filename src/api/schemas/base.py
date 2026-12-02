"""The primitives every schema in this package is built from.

Three decisions live here, made once so that thirty schemas cannot each make
them differently.

**Money crosses the wire as a string.** Every amount in this system is a
``Decimal`` and has been since phase 1, for the reason the whole project exists:
a price that has been through a float is a price that has been quietly changed.
JSON's number type *is* a float in every client that will ever parse this --
``JSON.parse("0.1")`` in the Mini App produces an IEEE double -- so serialising a
``Decimal`` as a JSON number would throw away the exactness at the last hop, in
the one place nobody would think to look for it. A string round-trips.

**And it must round-trip exactly, which rules out the display formatter.**
:mod:`src.notifications.format` rounds, groups thousands and trims to a
readable width, because it writes for a human on a phone. Nothing here rounds:
:func:`to_wire` removes exponent notation and trailing fractional zeros, both of
which preserve the value, and touches nothing else. ``Decimal(to_wire(d)) == d``
for every finite ``d``, and a test says so.

**Timestamps are UTC and aware, or they are rejected.** A naive datetime reaching
the wire is a bug that shows up as an hour of drift in a report, months later, on
the one day of the year the offset changes. The owner's local time is a
*rendering* decision and belongs to the client, which knows the timezone because
``/system/state`` tells it.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Generic, TypeVar

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    WithJsonSchema,
)

T = TypeVar("T")


# ---------------------------------------------------------------------------
# Decimal on the wire
# ---------------------------------------------------------------------------


def to_wire(value: Decimal) -> str:
    """A ``Decimal`` as a string that parses back to the same ``Decimal``.

    ``format(x, "f")`` is what expands ``7E+4`` back to ``70000``; ``normalize()``
    would do the opposite and is the trap :mod:`src.notifications.format`
    documents. Trailing fractional zeros are dropped because a stop read out of a
    ``NUMERIC(38, 20)`` column arrives with twenty of them, and they carry no
    information -- ``Decimal("1.10") == Decimal("1.1")`` is true.
    """
    if not value.is_finite():
        raise ValueError(f"cannot serialise a non-finite Decimal: {value!r}")

    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    # ``-0`` and ``-0.00`` both land here; negative zero is not a thing the owner
    # should ever be shown, and it breaks string equality in tests.
    if text in {"", "-", "-0"}:
        return "0"
    return text


def _from_wire(value: Any) -> Any:
    """Accept a string or an integer; refuse a float, loudly.

    A JSON number for a money field means the client has already lost precision
    before the request was sent, and accepting it would hide that. The error says
    what to send instead, because the alternative is a developer staring at
    "value is not a valid decimal" for an hour.
    """
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        raise ValueError("a boolean is not an amount")
    if isinstance(value, float):
        raise ValueError(
            "send amounts as strings, not JSON numbers: "
            f'{value!r} should be "{value!r}". A JSON number is a float in every '
            "client, and this system is exact about money."
        )
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError("an empty string is not an amount")
        try:
            parsed = Decimal(text)
        except (InvalidOperation, ArithmeticError) as exc:
            raise ValueError(f"{value!r} is not a decimal number") from exc
        if not parsed.is_finite():
            raise ValueError(f"{value!r} is not a finite number")
        return parsed
    raise ValueError(f"expected a decimal string, got {type(value).__name__}")


#: Any exact quantity crossing the wire: prices, sizes, balances, P&L, ratios.
#: One type rather than several, because "which of these is money" is a question
#: the boundary should not have to answer -- they are all Decimals and they are
#: all strings on the wire.
Amount = Annotated[
    Decimal,
    BeforeValidator(_from_wire),
    PlainSerializer(to_wire, return_type=str, when_used="always"),
    WithJsonSchema(
        {
            "type": "string",
            "pattern": r"^-?\d+(\.\d+)?$",
            "description": "An exact decimal, as a string. Never a JSON number.",
            "examples": ["68412.5", "-12.4", "0"],
        }
    ),
]


def _require_utc(value: dt.datetime) -> dt.datetime:
    """Reject naive datetimes; normalise aware ones to UTC.

    Deliberately an *after* validator. A before validator sees the raw JSON
    string, which is not a datetime yet, so ``"2026-08-29T12:00:00"`` would slip
    past the tzinfo check and be parsed into a naive datetime afterwards -- which
    is precisely the value this exists to refuse.
    """
    if value.tzinfo is None:
        raise ValueError(
            "datetime must carry a timezone. This API speaks UTC; "
            "local time is the client's rendering decision."
        )
    return value.astimezone(dt.UTC)


#: An instant, always UTC, always aware.
Timestamp = Annotated[dt.datetime, AfterValidator(_require_utc)]


# ---------------------------------------------------------------------------
# Model bases
# ---------------------------------------------------------------------------


class ApiRequest(BaseModel):
    """Anything the client sends.

    ``extra="forbid"`` on purpose: a misspelled field that is silently ignored is
    a setting the owner believes they changed and did not. Better a 422 naming
    the key.
    """

    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
        str_strip_whitespace=True,
    )


class ApiResponse(BaseModel):
    """Anything the server sends.

    Frozen because a response object is a copied value, never a live row -- the
    rule the whole codebase follows and that ``reporting/queries.py`` models. If
    a handler wants to change one, it is building the wrong object.
    """

    model_config = ConfigDict(frozen=True, populate_by_name=True)


class Page(ApiResponse, Generic[T]):
    """A cursor-paginated slice.

    Cursors, not offsets. Every list in this app is a live feed -- signals
    arrive, trades change status -- and under a feed an offset silently skips or
    repeats rows as the window shifts beneath it. A cursor names a position, so
    it stays correct while the data moves.
    """

    items: tuple[T, ...] = ()
    #: Opaque. Pass it back as ``?cursor=`` for the next page. ``None`` means this
    #: was the last one -- distinct from an empty page, which can happen while
    #: more pages remain if a filter excluded everything in this window.
    next_cursor: str | None = None


class PageParams(ApiRequest):
    """The query half of :class:`Page`."""

    cursor: str | None = None
    limit: int = Field(default=50, ge=1, le=200)


__all__ = [
    "Amount",
    "ApiRequest",
    "ApiResponse",
    "Page",
    "PageParams",
    "Timestamp",
    "to_wire",
]
