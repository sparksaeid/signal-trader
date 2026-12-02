"""Starting against a schema the code has moved past.

Written after a migration that was generated, committed, tested against a
throwaway database -- and never applied to the running one. Nothing complained.
The process started, both exchange accounts reconciled clean, seventeen tasks
came up, and the first ``/start`` threw ``UndefinedTableError`` from inside an
aiogram middleware, in a traceback that mentioned neither migrations nor the
table's absence as a cause.

A deploy that half-works is the failure this project set out to make
impossible. So the check is at startup, by name, before anything reads a row.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from src.runtime.db import (
    SchemaOutOfDateError,
    applied_revision,
    check_migrations,
    head_revision,
)

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def head() -> str:
    """The newest revision, read in a *sync* fixture.

    Reading the migration scripts is a directory walk, and doing it inside an
    async test is blocking I/O on the event loop -- which the suite rejects,
    correctly, and which is the same mistake the first draft of the production
    check made.
    """
    revision = head_revision()
    assert revision is not None
    return revision


class TestReadingTheTwoRevisions:
    def test_the_code_knows_which_migration_is_newest(self) -> None:
        assert head_revision() is not None

    async def test_a_database_that_was_never_migrated_reports_nothing(
        self, db_engine: AsyncEngine
    ) -> None:
        """The test schema is built from the models, so it has no version table."""
        assert await applied_revision(db_engine) is None


class TestTheCheck:
    async def test_a_database_that_was_never_migrated_is_refused(
        self, db_engine: AsyncEngine
    ) -> None:
        with pytest.raises(SchemaOutOfDateError) as caught:
            await check_migrations(db_engine)

        assert "alembic upgrade head" in str(caught.value)

    async def test_being_behind_names_both_revisions_and_the_fix(
        self, db_engine: AsyncEngine, head: str
    ) -> None:
        """The exact case that shipped: one migration applied, one not."""
        stale = "b5c1e93a77d2"  # the revision before bot_dialog_state
        assert stale != head

        async with db_engine.begin() as conn:
            await conn.execute(
                text("CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(32))")
            )
            await conn.execute(text("DELETE FROM alembic_version"))
            await conn.execute(text("INSERT INTO alembic_version VALUES (:v)"), {"v": stale})
        try:
            with pytest.raises(SchemaOutOfDateError) as caught:
                await check_migrations(db_engine)

            message = str(caught.value)
            assert stale in message
            assert head in message
            assert "alembic upgrade head" in message
        finally:
            async with db_engine.begin() as conn:
                await conn.execute(text("DROP TABLE alembic_version"))

    async def test_a_current_database_passes_quietly(
        self, db_engine: AsyncEngine, head: str
    ) -> None:
        async with db_engine.begin() as conn:
            await conn.execute(
                text("CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(32))")
            )
            await conn.execute(text("DELETE FROM alembic_version"))
            await conn.execute(text("INSERT INTO alembic_version VALUES (:v)"), {"v": head})
        try:
            await check_migrations(db_engine)  # does not raise
        finally:
            async with db_engine.begin() as conn:
                await conn.execute(text("DROP TABLE alembic_version"))

    async def test_a_schema_ahead_of_the_code_is_allowed(self, db_engine: AsyncEngine) -> None:
        """Rolling the code back while the schema stays forward is deliberate,
        and the old code usually still works against the new columns."""
        async with db_engine.begin() as conn:
            await conn.execute(
                text("CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(32))")
            )
            await conn.execute(text("DELETE FROM alembic_version"))
            await conn.execute(text("INSERT INTO alembic_version VALUES ('deadbeefcafe')"))
        try:
            await check_migrations(db_engine)  # warns, does not raise
        finally:
            async with db_engine.begin() as conn:
                await conn.execute(text("DROP TABLE alembic_version"))
