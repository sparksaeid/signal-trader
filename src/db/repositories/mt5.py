"""Repositories for MT5 links, commands and events."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Sequence
from typing import ClassVar

from sqlalchemy import func, update

from src.db.base import utcnow
from src.db.models.mt5 import Mt5Command, Mt5Event, Mt5Link
from src.db.repositories.base import OwnerScopedRepository, Repository
from src.domain.enums import Mt5CommandStatus, Mt5LinkStatus


class Mt5LinkRepository(OwnerScopedRepository):
    model: ClassVar[type[Mt5Link]] = Mt5Link

    async def for_account(self, account_id: int) -> Mt5Link | None:
        stmt = self.scoped().where(Mt5Link.exchange_account_id == account_id)
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def get_for_update(self, link_id: int) -> Mt5Link | None:
        stmt = self.scoped().where(Mt5Link.id == link_id).with_for_update()
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def list_for_owner(self) -> Sequence[Mt5Link]:
        stmt = self.scoped().order_by(Mt5Link.id)
        return (await self.session.execute(stmt)).scalars().all()


class Mt5CommandRepository(OwnerScopedRepository):
    model: ClassVar[type[Mt5Command]] = Mt5Command

    async def get_by_uid(self, command_uid: str) -> Mt5Command | None:
        stmt = self.scoped().where(Mt5Command.command_uid == command_uid)
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def pending_for_link(self, link_id: int, *, limit: int = 10) -> Sequence[Mt5Command]:
        stmt = (
            self.scoped()
            .where(
                Mt5Command.link_id == link_id,
                Mt5Command.status == Mt5CommandStatus.PENDING,
            )
            .order_by(Mt5Command.seq)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        return (await self.session.execute(stmt)).scalars().all()

    async def list_for_link(self, link_id: int, *, limit: int = 50) -> Sequence[Mt5Command]:
        stmt = (
            self.scoped()
            .where(Mt5Command.link_id == link_id)
            .order_by(Mt5Command.id.desc())
            .limit(limit)
        )
        return (await self.session.execute(stmt)).scalars().all()

    async def max_seq(self, link_id: int) -> int:
        """The highest sequence already written for this link.

        ``Mt5Link.next_seq`` is the allocator, but it can fall behind rows
        written out of band -- a manual maintenance command, a restore, an old
        worker row. The unique ``(link_id, seq)`` then turns every new command
        into a 500 until the counter is repaired; one indexed max is cheaper
        than that outage.
        """
        stmt = self.scoped_on(Mt5Command, func.max(Mt5Command.seq)).where(
            Mt5Command.link_id == link_id
        )
        highest = (await self.session.execute(stmt)).scalar_one_or_none()
        return int(highest or 0)

    async def claim(self, command: Mt5Command) -> None:
        command.status = Mt5CommandStatus.SENT
        command.sent_at = utcnow()
        command.attempts += 1

    async def complete(
        self,
        command: Mt5Command,
        *,
        status: Mt5CommandStatus,
        result: dict,
    ) -> None:
        command.status = status
        command.result = result
        command.completed_at = utcnow()

    async def expire_stale(self, *, older_than: dt.datetime) -> int:
        stmt = (
            update(Mt5Command)
            .where(
                Mt5Command.status.in_((Mt5CommandStatus.PENDING, Mt5CommandStatus.SENT)),
                Mt5Command.created_at < older_than,
            )
            .values(status=Mt5CommandStatus.EXPIRED, completed_at=utcnow())
            .execution_options(synchronize_session=False)
        )
        result = await self.session.execute(stmt)
        return int(getattr(result, "rowcount", 0) or 0)


class Mt5EventRepository(OwnerScopedRepository):
    model: ClassVar[type[Mt5Event]] = Mt5Event

    async def add_event(self, *, link_id: int, kind: str, payload: dict) -> Mt5Event:
        row = Mt5Event(link_id=link_id, kind=kind, payload=payload)
        row.owner_id = self.owner_id
        self.session.add(row)
        return row


class Mt5LinkLookup(Repository):
    """Unscoped lookup used by the bridge credential-authenticated endpoints.

    The bridge presents a token, not a JWT, so the owner is discovered from the hash.
    This is the one place that may cross tenants, and it is named for it.
    """

    async def by_id(self, link_id: int) -> Mt5Link | None:
        return await self.session.get(Mt5Link, link_id)

    async def touch(self, link: Mt5Link) -> None:
        link.last_seen_at = utcnow()
        if link.status is Mt5LinkStatus.DEGRADED:
            link.status = Mt5LinkStatus.CONNECTED


def new_command_uid() -> str:
    return str(uuid.uuid4())
