"""Turning Decimals into something readable on a phone.

Three decisions are made here once, so that fifty templates do not each make
them differently.

**Latin digits, in a Persian message.** The owner reads Persian, but a price is
compared against the exchange's own app, pasted into a calculator, and read back
over the phone. Persian-Indic digits make all three harder and buy nothing --
they are decoration on the one part of the message that has to be exact.

**Trailing zeros are noise.** ``Decimal`` remembers the precision of the column
it came from, so a stop of 110000 arrives as
``110000.00000000000000000000``. Twenty zeros do not tell the owner anything and
push the number the length of a phone screen.

**A rounded number that reads as zero is a lie.** Rounding to two decimals is
right for USDT and wrong for a coin priced at 0.0000012, so every helper widens
its own precision rather than print a zero that is not one.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

#: What an absent value looks like. An em dash rather than "None", "null" or an
#: empty string: the owner should be able to see that the system had nothing to
#: say here, and tell that apart from a zero.
MISSING = "—"

#: The widest precision anything is ever printed at. Past this the value is a
#: rounding artefact rather than a price.
MAX_PRECISION = 18


def to_decimal(value: Any) -> Decimal | None:
    """Whatever the payload carried, as a Decimal -- or ``None``.

    Payloads are JSON, so a price is a *string* by the time it comes back out of
    the outbox. Accepting ints and Decimals too means the same filters work on a
    value read straight from a row.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value).strip())
    except (InvalidOperation, ValueError, ArithmeticError):
        return None


def number(value: Any, *, max_dp: int = 8, min_dp: int = 0, group: bool = True) -> str:
    """A number with its trailing zeros gone and its thousands grouped.

    ``max_dp`` is a ceiling, not a promise: a value that would round away to
    nothing is printed with as much precision as it needs, because "0" where the
    truth is 0.0000012 is the kind of wrong that gets acted on.
    """
    parsed = to_decimal(value)
    if parsed is None or not parsed.is_finite():
        return MISSING

    rounded = _quantize(parsed, max_dp)
    if rounded == 0 and parsed != 0:
        rounded = _quantize(parsed, MAX_PRECISION)

    text = _plain(rounded, min_dp=min_dp)
    return _group(text) if group else text


def money(value: Any, *, dp: int = 2) -> str:
    """A USDT amount: two decimals, unless two decimals would say zero."""
    return number(value, max_dp=dp, min_dp=dp)


def signed(value: Any, *, dp: int = 2) -> str:
    """A P&L figure, always carrying its sign.

    A plus in front of a profit is not decoration. The owner is reading this on
    a lock screen, and "12.40" and "-12.40" differ by one glyph that Persian
    right-to-left layout is entitled to move.
    """
    parsed = to_decimal(value)
    if parsed is None or not parsed.is_finite():
        return MISSING
    body = money(abs(parsed), dp=dp)
    if parsed > 0:
        return f"+{body}"
    if parsed < 0:
        return f"-{body}"
    return body


def percent(value: Any, *, dp: int = 2) -> str:
    """A percentage, stored as written: 2.5 means 2.5%."""
    parsed = to_decimal(value)
    if parsed is None or not parsed.is_finite():
        return MISSING
    return f"{number(parsed, max_dp=dp)}%"


def _quantize(value: Decimal, places: int) -> Decimal:
    exponent = Decimal(1).scaleb(-places)
    try:
        return value.quantize(exponent, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ArithmeticError):  # pragma: no cover - absurd magnitudes
        return value


def _plain(value: Decimal, *, min_dp: int) -> str:
    """Decimal's own string form, without exponents and without trailing zeros.

    ``normalize()`` strips the zeros but turns 110000 into ``1.1E+5``, so a
    positive exponent has to be spent back out before formatting.
    """
    normalized = value.normalize()
    if normalized == 0:
        normalized = Decimal(0)
    exponent = normalized.as_tuple().exponent
    if isinstance(exponent, int) and exponent > 0:
        normalized = normalized.quantize(Decimal(1))

    places = max(min_dp, -min(0, normalized.as_tuple().exponent))  # type: ignore[operator]
    return f"{normalized:.{places}f}"


def _group(text: str) -> str:
    """Thousands separators on the integer part only."""
    negative = text.startswith("-")
    body = text[1:] if negative else text
    whole, dot, fraction = body.partition(".")
    grouped = f"{int(whole):,}" if whole.isdigit() else whole
    return ("-" if negative else "") + grouped + dot + fraction


__all__ = [
    "MAX_PRECISION",
    "MISSING",
    "money",
    "number",
    "percent",
    "signed",
    "to_decimal",
]
