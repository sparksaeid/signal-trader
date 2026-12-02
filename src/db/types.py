"""Column types.

Every price, quantity and amount in this system is ``NUMERIC`` in the database
and ``Decimal`` in Python. All three reference projects used ``FLOAT``; binary
floating point cannot represent 0.1, and these values get compared against
exchange tick sizes and summed into P&L. ``tests/unit/test_no_float_columns.py``
walks the metadata and fails the build if a ``Float`` column ever appears.

Timestamps are always timezone-aware. The reference projects mixed naive
``datetime.utcnow()`` with aware values and then compared them, which is both a
crash and a silent off-by-one-timezone in daily-limit boundaries.
"""

from __future__ import annotations

from enum import StrEnum
from typing import TypeVar, cast

from sqlalchemy import DateTime, Enum, Numeric, String
from sqlalchemy.types import TypeEngine

# --- money -----------------------------------------------------------------

#: Base-asset quantities and prices. Wide enough for both meme-coin tick sizes
#: and BTC notional.
Amount = Numeric(38, 18)

#: USD-denominated values: balances, P&L, fees, notional caps.
Usd = Numeric(24, 8)

#: Percentages and ratios, stored as written (2.5 means 2.5%).
Pct = Numeric(9, 6)

#: Leverage multipliers and other small ratios.
Ratio = Numeric(12, 6)

# --- time ------------------------------------------------------------------

#: Always ``timestamptz``. There is no naive datetime anywhere in this schema.
Timestamp = DateTime(timezone=True)

# --- enums -----------------------------------------------------------------

_E = TypeVar("_E", bound=StrEnum)


def enum_column(
    enum_cls: type[_E],
    *,
    name: str,
    length: int = 32,
) -> TypeEngine[_E]:
    """A ``VARCHAR`` column constrained to one enum's values.

    ``native_enum=False`` deliberately: a PostgreSQL ``ENUM`` type cannot have a
    value removed and can only gain one outside a transaction, which makes every
    vocabulary change a special-case migration. A generated CHECK constraint
    gives the identical guarantee and drops and recreates cleanly.

    ``validate_strings=True`` so a bad value raises in Python rather than being
    handed to the database and rejected there, where the error is far less clear.
    """
    # SQLAlchemy types Enum loosely; the cast restores the element type so a
    # mistyped enum value is caught by mypy rather than at insert time.
    return cast(
        "TypeEngine[_E]",
        Enum(
            enum_cls,
            name=name,
            native_enum=False,
            length=length,
            validate_strings=True,
            values_callable=lambda cls: [member.value for member in cls],
        ),
    )


# --- short identifiers -----------------------------------------------------

#: Exchange symbols, order ids, currency codes and similar opaque short strings.
Symbol = String(64)
ExternalId = String(128)
Label = String(120)
