"""Guard: no floating-point column may ever hold money.

Phase 1 fills the metadata with real tables; until then this test asserts the
guard itself works, so it cannot silently rot into a no-op.
"""

from __future__ import annotations

import pytest
from sqlalchemy import Column, Float, Integer, Table

from src.db.base import Base

pytestmark = pytest.mark.unit

_BANNED = ("FLOAT", "REAL", "DOUBLE")


def _float_columns(metadata) -> list[str]:
    offenders = []
    for table in metadata.sorted_tables:
        for column in table.columns:
            if type(column.type).__name__.upper() in _BANNED:
                offenders.append(f"{table.name}.{column.name} ({column.type})")
    return offenders


def test_no_model_uses_a_float_column() -> None:
    offenders = _float_columns(Base.metadata)
    assert not offenders, (
        "Money must be NUMERIC/Decimal, never binary floating point. Offenders:\n  "
        + "\n  ".join(offenders)
    )


def test_the_guard_actually_detects_a_float() -> None:
    from sqlalchemy import MetaData

    md = MetaData()
    Table("bad", md, Column("id", Integer), Column("price", Float))
    assert _float_columns(md) == ["bad.price (FLOAT)"]
