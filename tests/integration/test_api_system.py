"""``/system`` -- the dashboard read, and the two switches.

What is worth asserting here is not that a handler returns JSON. It is that the
Mini App, the bot and the operator script are pressing **the same switch**: a
kill switch with two implementations is a kill switch that is engaged in one
place and not the other, and the owner cannot tell which.

The other property under test is subtler and cost a refactor to get right. A
mutation must answer with the state *after* itself. Reading it back through a
second transaction returns the state from before, because the first has not
committed -- so the owner presses stop and is told trading is still allowed.
"""

from __future__ import annotations

import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession
from sqlalchemy.orm import sessionmaker

from src.db.models.owner import Owner
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import Language, NotificationKind
from tests.support.api import OWNER_TG, bearer, build_app, client
from tests.support.billing import seed_subscription

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.fixture(scope="module")
def app() -> FastAPI:
    """Built once, outside the loop -- ``create_app`` touches the filesystem."""
    return build_app()


@pytest_asyncio.fixture
async def api_owner(session: AsyncSession) -> Owner:
    row = Owner(
        telegram_user_id=OWNER_TG,
        username="saeid",
        first_name="Saeid",
        language=Language.FA,
        timezone="Asia/Tehran",
    )
    session.add(row)
    await session.flush()
    await seed_subscription(session, row)
    return row


@pytest.fixture
def factory(db_conn: AsyncConnection, api_owner: Owner) -> UnitOfWorkFactory:
    maker = sessionmaker(
        bind=db_conn,
        class_=AsyncSession,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    return UnitOfWorkFactory(maker, int(api_owner.id))  # type: ignore[arg-type]


@pytest.fixture
def auth(api_owner: Owner) -> dict[str, str]:
    return bearer(int(api_owner.id))


class TestReadingTheState:
    async def test_it_answers_the_whole_dashboard_in_one_request(self, app, factory, auth) -> None:
        async with client(app, factory) as http:
            resp = await http.get("/api/v1/system/state", headers=auth)

        assert resp.status_code == 200
        body = resp.json()
        # Every field the dashboard needs, so a screen never has to fan out.
        for key in (
            "trading_allowed",
            "kill_switch",
            "accounts",
            "positions",
            "channels_total",
            "pending_notifications",
            "timezone",
            "live_trading_enabled",
        ):
            assert key in body, f"the dashboard needs {key}"

    async def test_the_owner_timezone_travels_with_it(self, app, factory, auth) -> None:
        """The client renders local time from this, not from the device.

        A phone in another country is not the authority on when the owner's
        trading day starts, and `daily_stat` is already keyed on their zone.
        """
        async with client(app, factory) as http:
            body = (await http.get("/api/v1/system/state", headers=auth)).json()
        assert body["timezone"] == "Asia/Tehran"

    async def test_it_is_never_cached(self, app, factory, auth) -> None:
        """A cached dashboard shows a position that is already closed, and the
        owner acts on it."""
        async with client(app, factory) as http:
            resp = await http.get("/api/v1/system/state", headers=auth)
        assert resp.headers["cache-control"] == "no-store"

    async def test_it_needs_a_token(self, app, factory) -> None:
        async with client(app, factory) as http:
            resp = await http.get("/api/v1/system/state")
        assert resp.status_code == 401
        assert resp.json()["code"] == "unauthenticated"


class TestTheKillSwitch:
    async def test_engaging_it_answers_with_the_state_after_itself(
        self, app, factory, auth
    ) -> None:
        """The refactor this test exists for.

        Reading the state back through a second transaction would answer from
        before the write, because this one has not committed -- so the owner
        presses stop and the screen says trading is still allowed.
        """
        async with client(app, factory) as http:
            resp = await http.post(
                "/api/v1/system/kill-switch",
                headers=auth,
                json={"engaged": True, "reason": "testing"},
            )

        assert resp.status_code == 200
        body = resp.json()
        assert body["kill_switch"] is True
        assert body["trading_allowed"] is False
        assert body["kill_reason"] == "testing"

    async def test_it_is_the_same_row_the_bot_and_the_script_press(
        self, app, factory, auth
    ) -> None:
        """One switch, three ways to press it."""
        async with client(app, factory) as http:
            await http.post("/api/v1/system/kill-switch", headers=auth, json={"engaged": True})

        async with factory.read_only() as uow:
            state = await uow.system.get()
            assert state.kill_switch_engaged is True
            assert state.engaged_by == "owner"

    async def test_it_tells_the_owner(self, app, factory, auth) -> None:
        """The app and the phone must not be able to disagree about whether
        trading is stopped, so the notification is written in the same
        transaction as the switch."""
        async with client(app, factory) as http:
            await http.post("/api/v1/system/kill-switch", headers=auth, json={"engaged": True})

        async with factory.read_only() as uow:
            rows = await uow.outbox.claim_due(limit=20)
            kinds = [r.kind for r in rows]
        assert NotificationKind.KILL_SWITCH in kinds

    async def test_releasing_it_restores_trading(self, app, factory, auth) -> None:
        async with client(app, factory) as http:
            await http.post("/api/v1/system/kill-switch", headers=auth, json={"engaged": True})
            body = (
                await http.post("/api/v1/system/kill-switch", headers=auth, json={"engaged": False})
            ).json()

        assert body["kill_switch"] is False
        assert body["trading_allowed"] is True

    async def test_pressing_it_twice_does_not_send_two_messages(self, app, factory, auth) -> None:
        """A double tap on a laggy connection is one decision, not two."""
        async with client(app, factory) as http:
            for _ in range(3):
                await http.post("/api/v1/system/kill-switch", headers=auth, json={"engaged": True})

        async with factory.read_only() as uow:
            rows = await uow.outbox.claim_due(limit=20)
            kills = [r for r in rows if r.kind is NotificationKind.KILL_SWITCH]
        assert len(kills) == 1


class TestPausing:
    async def test_a_pause_stops_trading_without_the_kill_switch(self, app, factory, auth) -> None:
        async with client(app, factory) as http:
            body = (await http.post("/api/v1/system/pause", headers=auth, json={"hours": 4})).json()

        assert body["trading_allowed"] is False
        assert body["kill_switch"] is False, "a pause is not a halt"
        assert body["paused_until"] is not None

    async def test_zero_hours_lifts_it(self, app, factory, auth) -> None:
        async with client(app, factory) as http:
            await http.post("/api/v1/system/pause", headers=auth, json={"hours": 4})
            body = (await http.post("/api/v1/system/pause", headers=auth, json={"hours": 0})).json()

        assert body["trading_allowed"] is True

    async def test_it_refuses_a_pause_longer_than_a_day(self, app, factory, auth) -> None:
        """Beyond a day it is a decision, not a breather -- and the kill switch
        is the honest way to express one, because it survives a restart and
        records who engaged it."""
        async with client(app, factory) as http:
            resp = await http.post("/api/v1/system/pause", headers=auth, json={"hours": 72})

        assert resp.status_code == 422
        body = resp.json()
        assert body["code"] == "validation_failed"
        assert body["detail"]["max"] == 24
