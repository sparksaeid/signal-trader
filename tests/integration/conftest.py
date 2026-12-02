"""Database fixtures for integration tests.

Runs against a real PostgreSQL, never SQLite: this schema leans on partial unique
indexes, ``NUMERIC`` semantics, arrays, JSONB and ``ON CONFLICT``, none of which
SQLite reproduces faithfully. A test suite that passed on SQLite would be
testing a different database than the one that holds the money.

Each test runs inside a transaction that is rolled back afterwards, so the suite
leaves nothing behind and tests cannot see each other's rows.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from typing import NoReturn

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from src.config.settings import get_settings
from src.db.models import Base


@pytest.fixture(scope="session")
def test_database_url() -> str:
    """Prefer an explicit test DSN; otherwise derive ``<db>_test`` from the main one.

    A *sync* fixture on purpose: reading ``.env`` touches the filesystem, and
    doing that inside an async fixture is blocking I/O on the event loop --
    which blockbuster rejects, correctly.

    Deriving rather than reusing matters: running the suite must never be able to
    truncate the database the developer is also using by hand.
    """
    explicit = os.environ.get("TEST_DATABASE_URL")
    if explicit:
        return explicit
    base = get_settings().database.url
    head, _, name = base.rpartition("/")
    return f"{head}/{name}_test" if name and not name.endswith("_test") else base


POSTGRES_HINT = "start it with: docker compose -f docker/compose.yml up -d postgres"


def skip_no_postgres(exc: BaseException) -> NoReturn:
    """Skip when PostgreSQL simply is not running -- but never in CI.

    A developer without Docker should get one clear skip line rather than a wall
    of connection tracebacks. In CI the database is always provided, so a
    connection failure there means the workflow is misconfigured; skipping would
    turn the entire integration suite green while testing nothing, which is worse
    than a red build.
    """
    detail = f"PostgreSQL is not reachable ({type(exc).__name__}: {exc})"
    if os.environ.get("CI"):
        pytest.fail(f"{detail} -- CI must provide a database, so this is a real failure.")
    pytest.skip(f"{detail}; {POSTGRES_HINT}")


async def _ensure_database(url: str) -> None:
    """Create the test database if it is missing.

    ``CREATE DATABASE`` cannot run inside a transaction, hence AUTOCOMMIT.
    """
    head, _, name = url.rpartition("/")
    admin = create_async_engine(f"{head}/postgres", isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            from sqlalchemy import text

            exists = await conn.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": name}
            )
            if not exists:
                await conn.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        await admin.dispose()


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def db_engine(test_database_url: str) -> AsyncIterator[AsyncEngine]:
    url = test_database_url
    try:
        await _ensure_database(url)
    except (OSError, ConnectionError) as exc:
        skip_no_postgres(exc)

    engine = create_async_engine(url, poolclass=None)

    # The schema is built from the same metadata the migration is generated from,
    # and a separate test asserts the migration and the metadata agree -- so this
    # is fast without being a different schema.
    async with engine.begin() as conn:
        await conn.exec_driver_sql(
            "CREATE OR REPLACE FUNCTION sst_num_sum(numeric[]) RETURNS numeric "
            "LANGUAGE sql IMMUTABLE PARALLEL SAFE RETURNS NULL ON NULL INPUT "
            "AS $$ SELECT COALESCE(SUM(v), 0) FROM unnest($1) AS v $$"
        )
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)

    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def db_conn(db_engine: AsyncEngine) -> AsyncIterator[AsyncConnection]:
    """A connection with an outer transaction that is always rolled back."""
    async with db_engine.connect() as conn:
        transaction = await conn.begin()
        try:
            yield conn
        finally:
            await transaction.rollback()


@pytest_asyncio.fixture
async def session(db_conn: AsyncConnection) -> AsyncIterator[AsyncSession]:
    factory = sessionmaker(
        bind=db_conn,
        class_=AsyncSession,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    async with factory() as s:
        yield s


@pytest_asyncio.fixture
async def owner(session: AsyncSession):
    from src.db.base import utcnow
    from src.db.models.billing import Subscription, SubscriptionPlan
    from src.db.models.owner import Owner
    from src.domain.enums import SubscriptionStatus

    row = Owner(telegram_user_id=424242, username="tester", first_name="Test")
    session.add(row)
    await session.flush()

    # Every integration tenant is a paying tenant unless a test says otherwise.
    # Without this the billing gate would refuse every channel/account create
    # before the test reached the behaviour it is about.
    import datetime as dt

    from src.domain.enums import SubscriptionSource

    plan = SubscriptionPlan(
        code=f"test-base-{row.id}",
        name_fa="پایه",
        name_en="Base",
        duration_days=30,
        price_usd=0,
        max_accounts=10,
        max_channels=10,
    )
    session.add(plan)
    await session.flush()
    now = utcnow()
    session.add(
        Subscription(
            owner_id=row.id,
            plan_id=plan.id,
            status=SubscriptionStatus.ACTIVE,
            period_start=now - dt.timedelta(days=1),
            period_end=now + dt.timedelta(days=30),
            source=SubscriptionSource.ADMIN,
        )
    )
    await session.flush()
    return row


@pytest_asyncio.fixture
async def other_owner(session: AsyncSession):
    """A second owner, so tenant isolation can actually be tested rather than assumed."""
    from src.db.models.owner import Owner

    row = Owner(telegram_user_id=999999, username="other", first_name="Other")
    session.add(row)
    await session.flush()
    return row


# ---------------------------------------------------------------------------
# The execution stack
# ---------------------------------------------------------------------------
#
# Shared here rather than imported between test modules, so no module has to
# re-declare another's fixture as a parameter -- which is what made three files
# carry a per-signature lint suppression.


@pytest.fixture
def market():
    """The venue's rules and its price, the latter movable by the test."""
    from src.exchanges.paper import StaticMarketData
    from tests.support.world import BTC, MARK, SYMBOL

    return StaticMarketData({SYMBOL: BTC}, {SYMBOL: MARK})


@pytest.fixture
def adapter(market):
    """The paper simulator, frictionless, driving off ``market``.

    Frictionless so an assertion is about the one behaviour it names; fees and
    slippage have their own tests in the adapter's own suite.
    """
    from decimal import Decimal

    from src.exchanges.paper import PaperConfig, PaperExchangeAdapter

    return PaperExchangeAdapter(
        PaperConfig(
            account_id=1,
            starting_balance=Decimal(10_000),
            taker_fee_bps=Decimal(0),
            maker_fee_bps=Decimal(0),
            slippage_bps=Decimal(0),
            default_leverage=5,
        ),
        market,
    )


@pytest_asyncio.fixture
async def uow_factory(db_conn, owner):
    """A factory whose sessions all join the test's outer transaction.

    The executor opens several transactions on purpose -- that separation is the
    behaviour under test -- so it needs a real factory rather than the single
    ``session`` fixture. Every session it makes joins the same connection, so
    the whole run still rolls back at the end.
    """
    from sqlalchemy.orm import sessionmaker

    from src.db.uow import UnitOfWorkFactory

    factory = sessionmaker(
        bind=db_conn,
        class_=AsyncSession,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    return UnitOfWorkFactory(factory, owner.id)


@pytest_asyncio.fixture
async def world(session, owner, adapter):
    from decimal import Decimal

    from src.db.models.account import ExchangeAccount
    from src.db.models.channel import Channel
    from src.db.models.owner import OwnerDefaults
    from src.db.models.risk_profile import RiskProfile
    from src.domain.enums import (
        ChannelKind,
        ChannelMode,
        EntryOrderType,
        Environment,
        ExchangeCode,
    )
    from tests.support.world import World

    account = ExchangeAccount(
        owner_id=owner.id,
        label="paper",
        exchange_code=ExchangeCode.PAPER,
        environment=Environment.PAPER,
        is_enabled=True,
        priority=1,
        default_leverage=5,
    )
    profile = RiskProfile(
        owner_id=owner.id,
        name="default",
        is_default=True,
        risk_value=Decimal(1),
        tp_count=3,
        tp_shares=[Decimal(50), Decimal(30), Decimal(20)],
        max_entries=3,
        entry_allocation=[Decimal(50), Decimal(30), Decimal(20)],
        order_type=EntryOrderType.MARKET,
        # Everything under test is about orders, not about the calendar.
        trade_window_from=0,
        trade_window_to=23,
        max_signal_age_seconds=86_400,
    )
    channel = Channel(
        owner_id=owner.id,
        tg_chat_id=2221745662,
        title="Test Channel",
        kind=ChannelKind.CHANNEL,
        is_enabled=True,
    )
    session.add_all([account, profile, channel])
    await session.flush()

    session.add(
        OwnerDefaults(
            owner_id=owner.id,
            default_channel_mode=ChannelMode.MONITORING,
            monitoring_account_id=account.id,
            default_risk_profile_id=profile.id,
            default_size_multiplier=Decimal(1),
        )
    )
    await session.flush()

    adapter.account_id = account.id
    return World(owner=owner, account=account, profile=profile, channel=channel, session=session)


@pytest_asyncio.fixture
async def pool(settings, uow_factory, adapter, world):
    """The pool, with the paper adapter attached and its health recorded.

    The health check is not decoration. An account row starts at ``unknown``
    and the account gate refuses ``unknown`` on purpose, so a pool that never
    asked the venue how it is produces an account that can never trade -- which
    is what production does at startup, and therefore what a test must do too.
    """
    from src.runtime.adapters import AdapterPool

    made = AdapterPool(settings, uow_factory)
    made.attach(world.account.id, adapter, label="paper")
    await made.check_health()
    return made


@pytest.fixture
def locks():
    """One lock table for every component in a test, as in production.

    `src/runtime/application.py` builds a single `KeyedLocks` and hands it to
    the executor, the bracket manager and the closer. These fixtures used to let
    each component default to its own, which is a wiring production does not
    have -- and it hid a deadlock: `Closer.close` holds `trade_key` and, inside
    it, calls `BracketManager.sync`, which takes the same key. With separate
    tables that is two unrelated locks and the close returns; with the shared
    one it hung forever. Any test that crosses two components has to be wired
    the way the application wires them or it is testing a different program.
    """
    from src.runtime.locks import KeyedLocks

    return KeyedLocks()


@pytest.fixture
def executor(uow_factory, pool, locks):
    from src.trading.executor import Executor

    return Executor(uow_factory, pool, locks=locks)


@pytest.fixture
def brackets(uow_factory, pool, locks):
    from src.trading.bracket import BracketManager

    return BracketManager(uow_factory, pool, locks=locks)


@pytest.fixture
def trailing(uow_factory, pool, brackets):
    from src.trading.trailing import TrailingEngine

    return TrailingEngine(uow_factory, pool, brackets)


@pytest.fixture
def updates(uow_factory, brackets, trailing):
    from src.trading.updates import OrderUpdates

    return OrderUpdates(uow_factory, brackets, trailing)


@pytest.fixture
def reconciler(uow_factory, pool, updates, brackets):
    from src.trading.reconciler import Reconciler

    return Reconciler(uow_factory, pool, updates, brackets)
