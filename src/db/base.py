"""Declarative base, naming convention and the shared column mixins.

The naming convention matters more than it looks: without it, Alembic
autogenerate emits unnamed constraints, which cannot then be dropped by a later
migration on PostgreSQL. Setting it before the first model exists is the cheapest
possible fix for a problem that is expensive afterwards.
"""

from __future__ import annotations

import datetime as dt

from sqlalchemy import BigInteger, ForeignKey, Index, MetaData, func
from sqlalchemy.orm import DeclarativeBase, Mapped, declared_attr, mapped_column

from src.db.types import Timestamp

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)

    def __repr__(self) -> str:
        pk = getattr(self, "id", None)
        return f"<{type(self).__name__} id={pk}>"


class IdMixin:
    """A surrogate ``BIGINT`` primary key.

    BIGINT rather than INTEGER everywhere: one of the reference projects stored a
    Telegram user id in an ``Integer`` primary key, and Telegram ids now exceed
    the 32-bit signed range. Cheap insurance, applied uniformly.
    """

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)


class TimestampMixin:
    """``created_at`` / ``updated_at``, always timezone-aware.

    Defaults are *server*-side so a row inserted by a migration, a script or psql
    is stamped identically to one inserted by the ORM.
    """

    created_at: Mapped[dt.datetime] = mapped_column(
        Timestamp, nullable=False, server_default=func.now()
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        Timestamp, nullable=False, server_default=func.now(), onupdate=func.now()
    )


class OwnerScopedMixin:
    """Adds the ``owner_id`` foreign key that every tenant-scoped table carries.

    The column is only half of the fix. The other half is that every repository is
    constructed with an ``owner_id`` and filters on it, enforced by
    ``tests/unit/test_repositories_are_owner_scoped.py``. One reference project
    shipped six P&L queries with no user filter at all, so every user saw every
    other user's trading results.
    """

    @declared_attr
    @classmethod
    def owner_id(cls) -> Mapped[int]:
        return mapped_column(
            BigInteger,
            ForeignKey("owner.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )


def utcnow() -> dt.datetime:
    """Timezone-aware now. Never ``datetime.utcnow()``, which returns a naive value."""
    return dt.datetime.now(dt.UTC)


__all__ = [
    "NAMING_CONVENTION",
    "Base",
    "IdMixin",
    "Index",
    "OwnerScopedMixin",
    "TimestampMixin",
    "utcnow",
]
