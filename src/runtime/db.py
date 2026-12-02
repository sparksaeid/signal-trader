"""Opening the database: checking it is the right shape, and whose it is.

Both are needed by the application and by every operator script, and both were
being written out by hand each time.

The owner lookup has a failure mode worth having in one place: this is a
single-owner system, and a factory bound to the wrong owner id reads an empty
database and reports nothing wrong -- no channels, no accounts, no trades, no
error.

The migration check has a worse one, and it was found the expensive way. A
migration written but never applied leaves a process that starts perfectly,
trades perfectly, and throws ``UndefinedTableError`` the first time somebody
touches the one table nobody created -- in this case, on the owner's first
``/start``, inside a middleware, as a traceback that says nothing about
migrations. A deploy that half-works is the failure this project set out to
make impossible, so it is now checked once, at startup, by name.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from src.config.logging import get_logger
from src.config.settings import Settings
from src.db.session import create_engine, create_session_factory
from src.db.uow import UnitOfWork, UnitOfWorkFactory

log = get_logger(__name__)

#: The migration scripts, found relative to this file rather than to the current
#: directory -- a script run from anywhere still checks the right ones.
MIGRATIONS = Path(__file__).resolve().parents[2] / "alembic"


class OwnerNotFoundError(RuntimeError):
    """No owner row matches ``OWNER_TELEGRAM_ID``."""


class SchemaOutOfDateError(RuntimeError):
    """The database is behind the migrations this code ships with."""


async def resolve_owner_id(
    settings: Settings, session_factory: async_sessionmaker[AsyncSession]
) -> int:
    """The row id of the configured owner.

    Raises rather than defaulting to zero. An owner id that happens to match
    nothing produces a system that starts cleanly, watches no channels and
    trades nothing -- which looks like "quiet" rather than "misconfigured".
    """
    if settings.owner_telegram_id is None:
        raise OwnerNotFoundError("OWNER_TELEGRAM_ID is not set in .env")

    async with session_factory() as session:
        owner = await UnitOfWork(session, owner_id=0).owners.get_by_telegram_id(
            settings.owner_telegram_id
        )

    if owner is None:
        raise OwnerNotFoundError(
            f"no owner row for OWNER_TELEGRAM_ID={settings.owner_telegram_id}. "
            "Run: uv run python scripts/seed.py"
        )
    return int(owner.id)


@dataclass(frozen=True, slots=True)
class Revisions:
    """What the migration scripts on disk say.

    Both answers come back together because getting them is a directory walk,
    and doing it twice would mean doing it twice on the event loop -- which is
    exactly what the test suite caught the first draft of this doing.
    """

    #: The newest revision, or ``None`` when the scripts are absent or forked.
    head: str | None
    #: Every revision this checkout knows about, for telling "behind" from
    #: "ahead of code that has been rolled back".
    known: frozenset[str]


def read_revisions() -> Revisions:
    """Walk the migration scripts. **Blocking** -- callers use a thread.

    Missing scripts are not an error: an installed wheel legitimately has
    ``src`` without ``alembic``, and refusing to boot over that would turn a
    packaging choice into an outage.
    """
    if not MIGRATIONS.is_dir():
        return Revisions(head=None, known=frozenset())

    scripts = ScriptDirectory(str(MIGRATIONS))
    known = frozenset(script.revision for script in scripts.walk_revisions())
    heads = scripts.get_heads()
    if len(heads) != 1:
        log.warning("db.multiple_heads", heads=list(heads))
        return Revisions(head=None, known=known)
    return Revisions(head=heads[0], known=known)


def head_revision() -> str | None:
    """The newest migration this checkout ships. Blocking, like its source."""
    return read_revisions().head


async def applied_revision(engine: AsyncEngine) -> str | None:
    """What the database says it is. ``None`` when it has never been migrated."""
    async with engine.connect() as conn:
        exists = await conn.scalar(text("SELECT to_regclass('public.alembic_version')"))
        if exists is None:
            return None
        return await conn.scalar(text("SELECT version_num FROM alembic_version"))


async def check_migrations(engine: AsyncEngine) -> None:
    """Fail loudly, now, rather than obscurely, later.

    Raises when the database is behind. Ahead is only a warning: a rollback of
    the code while the schema stays forward is a deliberate operation, and the
    old code usually still works against the new columns -- so it is reported
    rather than refused.
    """
    revisions = await asyncio.to_thread(read_revisions)
    if revisions.head is None:
        log.warning("db.migrations_unknown", detail="no migration scripts alongside the code")
        return

    applied = await applied_revision(engine)
    if applied == revisions.head:
        log.debug("db.schema_current", revision=applied)
        return

    if applied is None:
        raise SchemaOutOfDateError(
            "this database has never been migrated. Run: uv run alembic upgrade head"
        )

    if applied not in revisions.known:
        log.warning("db.schema_ahead", applied=applied, head=revisions.head)
        return

    raise SchemaOutOfDateError(
        f"the database is at {applied} and this code expects {revisions.head}. "
        "A table it needs may not exist. Run: uv run alembic upgrade head"
    )


@asynccontextmanager
async def open_database(
    settings: Settings, *, bind_owner: bool = True
) -> AsyncIterator[tuple[AsyncEngine, UnitOfWorkFactory]]:
    """Engine plus a unit-of-work factory.

    ``bind_owner=True`` preserves the single-owner scripts and the legacy
    compatibility path: the factory is bound to the row named by
    ``OWNER_TELEGRAM_ID``. The multi-tenant platform uses ``bind_owner=False``
    and obtains a tenant-bound factory per request or per tenant runtime.

    Disposes the engine on the way out, including on an error -- a script that
    leaves connections open makes the next one fail on pool exhaustion for
    reasons that have nothing to do with it.
    """
    engine = create_engine(settings)
    try:
        # Before anything reads a row: a table that does not exist is not a
        # query that fails, it is a deploy that half-worked.
        await check_migrations(engine)
        session_factory = create_session_factory(engine)
        if bind_owner:
            owner_id = await resolve_owner_id(settings, session_factory)
            log.debug("db.opened", owner_id=owner_id)
            yield engine, UnitOfWorkFactory(session_factory, owner_id)
        else:
            log.debug("db.opened", owner_id="platform-root")
            yield engine, UnitOfWorkFactory(session_factory)
    finally:
        await engine.dispose()


__all__ = [
    "MIGRATIONS",
    "OwnerNotFoundError",
    "Revisions",
    "SchemaOutOfDateError",
    "applied_revision",
    "check_migrations",
    "head_revision",
    "open_database",
    "read_revisions",
    "resolve_owner_id",
]
