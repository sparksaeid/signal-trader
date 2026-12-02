"""Engine and session factory.

One engine for the process lifetime. The reference project opened and closed its
connection pool inside individual UI handlers on a *shared* pool object, which
tore connections out from under the trade monitor running concurrently.

``expire_on_commit=False`` because objects are routinely read after their
transaction closes -- expiring them would trigger a lazy refresh with no session,
which in an async context is not a slow query but an exception.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from src.config.settings import Settings


def create_engine(settings: Settings) -> AsyncEngine:
    return create_async_engine(
        settings.database.url,
        echo=settings.database.echo,
        pool_size=settings.database.pool_size,
        max_overflow=settings.database.max_overflow,
        pool_recycle=settings.database.pool_recycle,
        # A signal bot idles for hours between trades. Without pre-ping, the
        # first order after a quiet night meets a connection the server closed.
        pool_pre_ping=settings.database.pool_pre_ping,
        # Server-side prepared statements plus PgBouncer in transaction mode is a
        # known incompatibility; disabling the cache keeps deployment options open
        # at a cost that is irrelevant at this volume.
        connect_args={"statement_cache_size": 0},
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )


@asynccontextmanager
async def session_scope(
    factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    """A session with an explicit transaction that rolls back on any exception.

    The reference had no ``rollback()`` anywhere; a failed write left the session
    in a broken state that the next caller inherited.
    """
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except BaseException:
            await session.rollback()
            raise
