"""Repositories for the per-user Telegram session.

The tenant-facing repository is owner-scoped. The session supervisor legitimately
needs to list every connected session across tenants, so that one read lives in a
separate, explicitly named lookup class.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import ClassVar

from sqlalchemy import select

from src.db.base import utcnow
from src.db.models.telegram import TelegramSession
from src.db.repositories.base import OwnerScopedRepository, Repository
from src.domain.enums import TelegramSessionStatus


class TelegramSessionRepository(OwnerScopedRepository):
    model: ClassVar[type[TelegramSession]] = TelegramSession

    async def current(self) -> TelegramSession | None:
        stmt = (
            self.scoped()
            .where(
                TelegramSession.status.in_(
                    (
                        TelegramSessionStatus.PENDING,
                        TelegramSessionStatus.CONNECTED,
                        TelegramSessionStatus.ERROR,
                    )
                )
            )
            .order_by(TelegramSession.id.desc())
            .limit(1)
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def mark_connected(self, session: TelegramSession) -> None:
        session.status = TelegramSessionStatus.CONNECTED
        session.connected_at = utcnow()
        session.last_seen_at = utcnow()
        session.last_error = None

    async def mark_error(self, session: TelegramSession, reason: str) -> None:
        session.status = TelegramSessionStatus.ERROR
        session.last_error = reason[:2000]

    async def revoke(self, session: TelegramSession) -> None:
        session.status = TelegramSessionStatus.REVOKED
        session.revoked_at = utcnow()
        session.is_enabled = False

    async def mark_seen(self, session: TelegramSession) -> None:
        session.last_seen_at = utcnow()


class TelegramSessionLookup(Repository):
    """Cross-tenant session listing for the supervisor. Explicit by design."""

    async def list_connected(self, *, limit: int = 500) -> Sequence[TelegramSession]:
        stmt = (
            select(TelegramSession)
            .where(
                TelegramSession.status == TelegramSessionStatus.CONNECTED,
                TelegramSession.is_enabled.is_(True),
            )
            .order_by(TelegramSession.id)
            .limit(limit)
        )
        return (await self.session.execute(stmt)).scalars().all()

    async def list_recent(self, *, limit: int = 500) -> Sequence[TelegramSession]:
        stmt = (
            select(TelegramSession)
            .where(
                TelegramSession.status.in_(
                    (TelegramSessionStatus.CONNECTED, TelegramSessionStatus.ERROR)
                )
            )
            .order_by(TelegramSession.id)
            .limit(limit)
        )
        return (await self.session.execute(stmt)).scalars().all()
