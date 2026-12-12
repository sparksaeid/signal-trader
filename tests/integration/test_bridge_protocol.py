"""The hosted MT5 bridge contract, end to end against PostgreSQL."""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal

import pytest
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import sessionmaker

from src.db.base import utcnow
from src.db.models.account import BalanceSnapshot, ExchangeAccount
from src.db.models.mt5 import Mt5Command, Mt5Link
from src.db.models.owner import Owner
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import (
    Environment,
    ExchangeCode,
    Mt5CommandKind,
    Mt5CommandStatus,
    Mt5ConnectorMode,
    Mt5LinkStatus,
    VenueKind,
)
from src.security.crypto import SecretBox
from tests.support.api import api_settings, build_app, client

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.fixture
def app():
    return build_app(api_settings(bridge_token=SecretStr("bridge-test-secret")))


@pytest.fixture
def root_factory(db_conn) -> UnitOfWorkFactory:
    factory = sessionmaker(
        bind=db_conn,
        class_=AsyncSession,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    return UnitOfWorkFactory(factory)


async def _link(session: AsyncSession, *, password: str = "secret") -> Mt5Link:
    owner = Owner(telegram_user_id=777001, username="mt5")
    session.add(owner)
    await session.flush()
    account = ExchangeAccount(
        owner_id=owner.id,
        label="aron",
        exchange_code=ExchangeCode.MT5,
        environment=Environment.TESTNET,
        venue_kind=VenueKind.MT5,
        is_enabled=True,
    )
    session.add(account)
    await session.flush()
    box = SecretBox.from_settings_value("z" * 43 + "=")
    link = Mt5Link(
        owner_id=owner.id,
        exchange_account_id=account.id,
        mode=Mt5ConnectorMode.HOSTED,
        password_ct=b"",
        status=Mt5LinkStatus.PENDING,
        login=123456,
        server="AronGroups-Demo",
    )
    session.add(link)
    await session.flush()
    link.password_ct = box.encrypt_mt5_password(
        password, owner_id=owner.id, link_id=link.id, key_version=link.key_version
    )
    await session.flush()
    return link


async def test_the_bridge_can_list_and_provision_a_hosted_link(
    app, root_factory: UnitOfWorkFactory, session: AsyncSession
) -> None:
    link = await _link(session)
    headers = {"Authorization": "Bearer bridge-test-secret"}

    async with client(app, root_factory) as http:
        listed = await http.get("/api/v1/bridge/v1/accounts", headers=headers)
        assert listed.status_code == 200, listed.text
        assert listed.json()[0]["link_id"] == link.id

        provisioned = await http.post(
            f"/api/v1/bridge/v1/accounts/{link.id}/provision", headers=headers
        )
        assert provisioned.status_code == 200, provisioned.text
        body = provisioned.json()
        assert body["login"] == 123456
        assert body["password"] == "secret"
        assert provisioned.headers["Cache-Control"] == "no-store"

    await session.refresh(link)
    assert link.status is Mt5LinkStatus.PROVISIONING


async def test_a_command_is_polled_executed_and_settled_once(
    app, root_factory: UnitOfWorkFactory, session: AsyncSession
) -> None:
    link = await _link(session)
    owner_factory = root_factory.for_owner(link.owner_id)
    async with owner_factory() as uow:
        fresh = await uow.mt5_links.get(link.id)
        assert fresh is not None
        uow.session.add(
            Mt5Command(
                owner_id=fresh.owner_id,
                link_id=fresh.id,
                command_uid=str(uuid.uuid4()),
                seq=1,
                kind=Mt5CommandKind.OPEN,
                payload={"symbol": "EURUSD", "side": "BUY", "volume": "0.10"},
                status=Mt5CommandStatus.PENDING,
                expires_at=utcnow() + dt.timedelta(minutes=2),
            )
        )
        fresh.next_seq = 2

    headers = {"Authorization": "Bearer bridge-test-secret"}
    async with client(app, root_factory) as http:
        polled = await http.get(
            f"/api/v1/bridge/v1/commands?link_id={link.id}&wait=0", headers=headers
        )
        assert polled.status_code == 200, polled.text
        commands = polled.json()["commands"]
        assert len(commands) == 1
        command_id = commands[0]["id"]

        result = {
            "id": command_id,
            "status": "OK",
            "retcode": 10009,
            "ticket": 55,
            "filled_volume": "0.10",
            "price": "1.1000",
            # The worker posts the terminal's nested answer too. A strict
            # schema rejected it, which is exactly how a filled entry became a
            # cancelled trade with no position and no result.
            "result": {"retcode": 10009, "order": 55, "comment": "done"},
            # `sync_account` also carries the live orders/positions.
            "account": {"balance": "10000"},
            "orders": [{"ticket": 55, "symbol": "EURUSD."}],
            "positions": [],
        }
        first = await http.post("/api/v1/bridge/v1/results", json=result, headers=headers)
        assert first.status_code == 200, first.text
        # A repeated result is accepted and does not flip the outcome.
        second = await http.post("/api/v1/bridge/v1/results", json=result, headers=headers)
        assert second.status_code == 200, second.text

    async with owner_factory.read_only() as uow:
        row = await uow.mt5_commands.get_by_uid(command_id)
        assert row is not None
        assert row.status is Mt5CommandStatus.OK
        assert row.result is not None
        assert row.result["ticket"] == 55
        assert row.result["result"]["retcode"] == 10009
        assert row.result["orders"][0]["ticket"] == 55


async def test_max_seq_sees_a_command_written_out_of_band(
    app, root_factory: UnitOfWorkFactory, session: AsyncSession
) -> None:
    """The allocator can lag rows written by maintenance or a restore.

    The unique ``(link_id, seq)`` then turns every new command into a 500 --
    which is what happened on 2026-12-08 when a manual command advanced max(seq)
    past ``mt5_link.next_seq``. ``max_seq`` is the repair the allocator consults.
    """
    link = await _link(session)
    owner_factory = root_factory.for_owner(link.owner_id)
    async with owner_factory() as uow:
        fresh = await uow.mt5_links.get(link.id)
        assert fresh is not None
        fresh.next_seq = 2
        uow.session.add(
            Mt5Command(
                owner_id=fresh.owner_id,
                link_id=fresh.id,
                command_uid=str(uuid.uuid4()),
                seq=9,
                kind=Mt5CommandKind.PING,
                payload={"symbols": ["XAUUSD."]},
                status=Mt5CommandStatus.PENDING,
                expires_at=utcnow() + dt.timedelta(minutes=2),
            )
        )

    async with owner_factory.read_only() as uow:
        assert await uow.mt5_commands.max_seq(link.id) == 9


async def test_an_expired_command_is_not_delivered(
    app, root_factory: UnitOfWorkFactory, session: AsyncSession
) -> None:
    link = await _link(session)
    owner_factory = root_factory.for_owner(link.owner_id)
    async with owner_factory() as uow:
        uow.session.add(
            Mt5Command(
                owner_id=link.owner_id,
                link_id=link.id,
                command_uid=str(uuid.uuid4()),
                seq=1,
                kind=Mt5CommandKind.PING,
                payload={},
                status=Mt5CommandStatus.PENDING,
                expires_at=utcnow() - dt.timedelta(seconds=1),
            )
        )

    headers = {"Authorization": "Bearer bridge-test-secret"}
    async with client(app, root_factory) as http:
        polled = await http.get(
            f"/api/v1/bridge/v1/commands?link_id={link.id}&wait=0", headers=headers
        )
    assert polled.status_code == 200
    assert polled.json()["commands"] == []


async def test_heartbeat_updates_account_and_link(
    app, root_factory: UnitOfWorkFactory, session: AsyncSession
) -> None:
    link = await _link(session)
    headers = {"Authorization": "Bearer bridge-test-secret"}
    async with client(app, root_factory) as http:
        beat = await http.post(
            "/api/v1/bridge/v1/heartbeat",
            headers=headers,
            json={
                "link_id": link.id,
                "terminal_connected": True,
                "account": {"balance": "10000", "equity": "10010", "currency": "USD"},
                "positions": [],
            },
        )
    assert beat.status_code == 200, beat.text

    await session.refresh(link)
    assert link.status is Mt5LinkStatus.CONNECTED
    assert link.account_snapshot is not None
    assert link.account_snapshot["equity"] == "10010"


async def test_heartbeat_samples_balance_at_most_once_per_window(
    app, root_factory: UnitOfWorkFactory, session: AsyncSession
) -> None:
    """The dashboard's balance curve comes from sampled rows, not every beat."""
    link = await _link(session)
    headers = {"Authorization": "Bearer bridge-test-secret"}
    async with client(app, root_factory) as http:
        for balance in ("10000", "10050"):
            beat = await http.post(
                "/api/v1/bridge/v1/heartbeat",
                headers=headers,
                json={
                    "link_id": link.id,
                    "terminal_connected": True,
                    "account": {
                        "balance": balance,
                        "equity": balance,
                        "currency": "USD",
                        "margin_free": "9000",
                        "margin_used": "1000",
                    },
                    "positions": [],
                },
            )
            assert beat.status_code == 200, beat.text

    rows = (
        (
            await session.execute(
                select(BalanceSnapshot)
                .where(BalanceSnapshot.exchange_account_id == link.exchange_account_id)
                .order_by(BalanceSnapshot.taken_at)
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1
    assert rows[0].total == Decimal("10000")
    assert rows[0].equity_usd == Decimal("10000")
    assert rows[0].free == Decimal("9000")
    assert rows[0].used == Decimal("1000")
    assert rows[0].asset == "USD"


async def test_a_zeroed_first_heartbeat_is_corrected_within_the_window(
    app, root_factory: UnitOfWorkFactory, session: AsyncSession
) -> None:
    """A terminal reports zeros for a beat before the broker's state arrives.

    The five-minute sample window then froze that zero on the account card (the
    real Aron account showed 0 while the venue held 10.66). The first funded
    heartbeat must overwrite the same bucket, not wait for the next one.
    """
    link = await _link(session)
    headers = {"Authorization": "Bearer bridge-test-secret"}
    async with client(app, root_factory) as http:
        for balance in ("0", "10.66"):
            beat = await http.post(
                "/api/v1/bridge/v1/heartbeat",
                headers=headers,
                json={
                    "link_id": link.id,
                    "terminal_connected": True,
                    "account": {
                        "balance": balance,
                        "equity": balance,
                        "currency": "USD",
                        "margin_free": balance,
                        "margin_used": "0",
                    },
                    "positions": [],
                },
            )
            assert beat.status_code == 200, beat.text

    rows = (
        (
            await session.execute(
                select(BalanceSnapshot)
                .where(BalanceSnapshot.exchange_account_id == link.exchange_account_id)
                .order_by(BalanceSnapshot.taken_at)
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1
    assert rows[0].total == Decimal("10.66")
    assert rows[0].equity_usd == Decimal("10.66")
    assert rows[0].free == Decimal("10.66")
    assert rows[0].used == Decimal("0")
