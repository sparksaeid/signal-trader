"""Repository base classes.

The owner filter is applied in exactly one place. Every owner-scoped repository
builds its queries from :meth:`OwnerScopedRepository.scoped`, which is the only
statement constructor they are allowed to use --
``tests/unit/test_repositories_are_owner_scoped.py`` walks the AST and fails the
build if a repository calls ``select()`` directly on a scoped model.

That guard exists because one reference project shipped six P&L queries with no
user filter, so every user saw every other user's trading results. "Remember to
filter" is not a control; a base class and a test are.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, ClassVar, TypeVar

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.db.base import Base

M = TypeVar("M", bound=Base)


class Repository:
    """A repository over an unscoped table (market data, idempotency keys)."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session


class OwnerScopedRepository(Repository):
    """A repository whose every query is filtered to one owner."""

    #: Set by each subclass. Must be a model carrying ``owner_id``.
    model: ClassVar[type[Any]]

    def __init__(self, session: AsyncSession, owner_id: int) -> None:
        super().__init__(session)
        self.owner_id = owner_id

    # -- statement construction -------------------------------------------

    def scoped(self, *entities: Any) -> Select[Any]:
        """A ``SELECT`` already restricted to this owner.

        Every read in a scoped repository starts here.
        """
        return self.scoped_on(self.model, *entities)

    def scoped_on(self, model: Any, *entities: Any) -> Select[Any]:
        """The same, for a different owner-scoped model.

        A repository legitimately needs to read a neighbouring table -- resolving
        a risk profile walks routing and account rows. Routing that through here
        rather than a raw ``select()`` keeps the owner filter in exactly one
        place, which is what ``tests/unit/test_owner_scoping.py`` enforces.
        """
        stmt = select(*(entities or (model,)))
        return stmt.where(model.owner_id == self.owner_id)

    # -- common operations -------------------------------------------------

    async def get(self, entity_id: int) -> Any | None:
        """By primary key, but still owner-filtered.

        ``session.get()`` would be one query shorter and would happily return
        another owner's row. Not worth it.
        """
        result = await self.session.execute(self.scoped().where(self.model.id == entity_id))
        return result.scalar_one_or_none()

    async def list_all(self, *, limit: int | None = None, offset: int = 0) -> Sequence[Any]:
        stmt = self.scoped().order_by(self.model.id)
        if offset:
            stmt = stmt.offset(offset)
        if limit is not None:
            stmt = stmt.limit(limit)
        return (await self.session.execute(stmt)).scalars().all()

    async def count(self) -> int:
        stmt = self.scoped(func.count()).select_from(self.model)
        return (await self.session.execute(stmt)).scalar_one()

    def add(self, obj: Any) -> Any:
        """Stage a new row, stamping the owner so a caller cannot get it wrong."""
        obj.owner_id = self.owner_id
        self.session.add(obj)
        return obj

    async def delete(self, obj: Any) -> None:
        await self.session.delete(obj)
