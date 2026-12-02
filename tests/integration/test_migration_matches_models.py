"""The migration must build exactly the schema the models describe.

A model changed without a matching migration is the worst kind of deploy: it
succeeds, the app starts, and then fails on the first query that touches the
column nobody created. CI runs the same check; having it here means it fails on
the developer's machine first, which is cheaper.

The comparison is done the only way that proves anything -- build a throwaway
database from the migrations alone, then ask Alembic what it would still want to
change.
"""

from __future__ import annotations

import asyncio
import os

import pytest
import pytest_asyncio
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from src.db.models import Base
from tests.integration.conftest import skip_no_postgres

pytestmark = pytest.mark.integration

SCRATCH_SUFFIX = "_migration_check"

#: Alembic reports these even when nothing is wrong. Partial and expression
#: indexes render differently coming from the database than from the model, and
#: CHECK constraints are not compared at all -- so a diff entry of these kinds is
#: noise. Anything else is a genuine drift.
IGNORED_DIFF_KINDS = {
    "add_index",
    "remove_index",
    "add_constraint",
    "remove_constraint",
}


async def _recreate(admin_url: str, name: str) -> None:
    admin = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            await conn.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        await admin.dispose()


async def _run_alembic(url: str) -> tuple[int, str]:
    """Run the migrations in a subprocess.

    A subprocess rather than the Alembic API: ``alembic/env.py`` calls
    ``asyncio.run`` itself, which cannot be nested inside the test's loop. It is
    also what CI and the Docker entrypoint actually do, so this exercises the
    real path.
    """
    process = await asyncio.create_subprocess_exec(
        "uv",
        "run",
        "alembic",
        "-x",
        f"url={url}",
        "upgrade",
        "head",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    out, _ = await process.communicate()
    return process.returncode or 0, out.decode("utf-8", errors="replace")


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def migrated_url(test_database_url: str) -> str:
    head, _, name = test_database_url.rpartition("/")
    scratch_name = f"{name}{SCRATCH_SUFFIX}"
    scratch_url = f"{head}/{scratch_name}"

    try:
        await _recreate(f"{head}/postgres", scratch_name)
    except (OSError, ConnectionError) as exc:
        skip_no_postgres(exc)
    code, output = await _run_alembic(scratch_url)
    if code != 0:
        pytest.fail(f"alembic upgrade head failed ({code}):\n{output}")
    return scratch_url


async def test_migrations_apply_to_an_empty_database(migrated_url: str) -> None:
    """If this fails, deploying to a fresh environment fails."""
    engine = create_async_engine(migrated_url)
    try:
        async with engine.connect() as conn:
            tables = (
                (
                    await conn.execute(
                        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                    )
                )
                .scalars()
                .all()
            )
    finally:
        await engine.dispose()

    expected = {t.name for t in Base.metadata.sorted_tables} | {"alembic_version"}
    assert set(tables) == expected


async def test_the_helper_function_the_check_constraints_need_exists(
    migrated_url: str,
) -> None:
    """`sst_num_sum` backs the "shares sum to 100" constraints. A migration that
    creates the tables but not the function leaves them unenforceable."""
    engine = create_async_engine(migrated_url)
    try:
        async with engine.connect() as conn:
            total = await conn.scalar(text("SELECT sst_num_sum(ARRAY[50,30,20]::numeric[])"))
    finally:
        await engine.dispose()
    assert total == 100


async def test_models_and_migrations_have_not_drifted(migrated_url: str) -> None:
    """Alembic must have nothing left to say about the migrated schema."""
    engine = create_async_engine(migrated_url)
    try:
        async with engine.connect() as conn:
            diffs = await conn.run_sync(
                lambda sync_conn: compare_metadata(
                    MigrationContext.configure(sync_conn, opts={"compare_type": True}),
                    Base.metadata,
                )
            )
    finally:
        await engine.dispose()

    real = [d for d in diffs if _kind(d) not in IGNORED_DIFF_KINDS]
    assert not real, (
        "the models and the migrations disagree. Generate a migration with:\n"
        "  make revision m='describe the change'\n\n" + "\n".join(repr(d) for d in real)
    )


def _kind(diff: object) -> str:
    """Alembic yields either a tuple whose first element names the change, or a
    list of such tuples for multi-column operations."""
    if isinstance(diff, list):
        return _kind(diff[0]) if diff else ""
    if isinstance(diff, tuple) and diff and isinstance(diff[0], str):
        return diff[0]
    return ""
