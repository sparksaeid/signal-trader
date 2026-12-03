"""The admin surface: who may call it, and what a grant actually does.

v1 activates subscriptions by hand, so these routes *are* the billing system.
Two properties decide whether that is safe:

* a normal user cannot reach them, no matter what the Mini App renders;
* a grant is visible to the tenant's own requests, because the entitlement is
  read from the row rather than copied into a token.

The last-admin guard is here too. It is the one refusal that protects the
operator from themselves: demoting the only admin locks every admin route.
"""

from __future__ import annotations

import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession
from sqlalchemy.orm import sessionmaker

from src.db.models.owner import Owner
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import Role
from tests.support.api import bearer, build_app, client

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.fixture(scope="module")
def app() -> FastAPI:
    """Built once, outside the loop -- ``create_app`` reads the filesystem."""
    return build_app()


@pytest_asyncio.fixture
async def admin(session: AsyncSession) -> Owner:
    row = Owner(
        telegram_user_id=880000001,
        username="operator",
        first_name="Operator",
        role=Role.ADMIN,
    )
    session.add(row)
    await session.flush()
    return row


@pytest_asyncio.fixture
async def member(session: AsyncSession) -> Owner:
    """A user with no subscription: the grant below is their first."""
    row = Owner(telegram_user_id=880000002, username="member", first_name="Member")
    session.add(row)
    await session.flush()
    return row


@pytest.fixture
def factory(db_conn: AsyncConnection, admin: Owner) -> UnitOfWorkFactory:
    maker = sessionmaker(
        bind=db_conn,
        class_=AsyncSession,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    return UnitOfWorkFactory(maker, int(admin.id))


@pytest.fixture
def admin_auth(admin: Owner) -> dict[str, str]:
    return bearer(int(admin.id), telegram_user_id=int(admin.telegram_user_id))


@pytest.fixture
def member_auth(member: Owner) -> dict[str, str]:
    return bearer(int(member.id), telegram_user_id=int(member.telegram_user_id))


async def test_a_normal_user_cannot_list_the_users(app, factory, member_auth) -> None:
    async with client(app, factory) as http:
        refused = await http.get("/api/v1/admin/users", headers=member_auth)

    assert refused.status_code == 403
    assert refused.json()["code"] == "forbidden"
    assert refused.json()["detail"]["reason"] == "admin_required"


async def test_a_normal_user_cannot_grant_a_subscription(app, factory, member, member_auth) -> None:
    body = {"owner_id": member.id, "plan_code": "monthly", "action": "GRANT"}
    async with client(app, factory) as http:
        refused = await http.post("/api/v1/admin/subscriptions", headers=member_auth, json=body)

    assert refused.status_code == 403

    async with client(app, factory) as http:
        still_none = await http.get("/api/v1/subscriptions/me", headers=member_auth)
    assert still_none.json()["status"] is None


async def test_the_admin_sees_a_bare_user_and_grants_a_plan(
    app, factory, admin_auth, member, member_auth
) -> None:
    async with client(app, factory) as http:
        listed = await http.get("/api/v1/admin/users", headers=admin_auth)
        assert listed.status_code == 200, listed.text
        row = next(item for item in listed.json() if item["owner"]["id"] == member.id)
        assert row["subscription_status"] is None
        assert row["plan_code"] is None

        granted = await http.post(
            "/api/v1/admin/subscriptions",
            headers=admin_auth,
            json={"owner_id": member.id, "plan_code": "monthly", "action": "GRANT"},
        )
        assert granted.status_code == 200, granted.text
        body = granted.json()
        assert body["status"] == "active"
        assert body["plan"]["code"] == "monthly"
        assert body["entitlements"]["can_trade"] is True

    async with client(app, factory) as http:
        mine = await http.get("/api/v1/subscriptions/me", headers=member_auth)
    assert mine.status_code == 200, mine.text
    assert mine.json()["entitlements"]["can_trade"] is True, mine.text


async def test_suspension_and_reactivation_take_effect_immediately(
    app, factory, admin_auth, member, member_auth
) -> None:
    grant = {"owner_id": member.id, "plan_code": "monthly", "action": "GRANT"}
    async with client(app, factory) as http:
        await http.post("/api/v1/admin/subscriptions", headers=admin_auth, json=grant)

        suspended = await http.post(
            "/api/v1/admin/subscriptions",
            headers=admin_auth,
            json={**grant, "action": "SUSPEND"},
        )
        assert suspended.status_code == 200, suspended.text
        assert suspended.json()["entitlements"]["can_trade"] is False

        # Read-only access survives; a suspension never blinds the user.
        mine = await http.get("/api/v1/subscriptions/me", headers=member_auth)
        assert mine.status_code == 200
        assert mine.json()["entitlements"]["can_read"] is True

        reactivated = await http.post(
            "/api/v1/admin/subscriptions",
            headers=admin_auth,
            json={**grant, "action": "REACTIVATE"},
        )
        assert reactivated.status_code == 200, reactivated.text
        assert reactivated.json()["entitlements"]["can_trade"] is True


async def test_the_last_admin_cannot_demote_themselves(app, factory, admin, admin_auth) -> None:
    async with client(app, factory) as http:
        refused = await http.patch(
            f"/api/v1/admin/users/{admin.id}",
            headers=admin_auth,
            json={"role": "user"},
        )

    assert refused.status_code == 409
    assert refused.json()["detail"]["reason"] == "cannot_demote_last_admin"


async def test_a_plan_code_cannot_be_created_twice(app, factory, admin_auth) -> None:
    plan = {
        "code": "vip",
        "name_fa": "ویژه",
        "name_en": "VIP",
        "duration_days": 90,
        "price_usd": "79",
        "max_accounts": 3,
        "max_channels": 20,
    }
    async with client(app, factory) as http:
        first = await http.post("/api/v1/admin/plans", headers=admin_auth, json=plan)
        assert first.status_code == 201, first.text

        second = await http.post("/api/v1/admin/plans", headers=admin_auth, json=plan)
        assert second.status_code == 409
        assert second.json()["detail"]["reason"] == "plan_code_exists"


async def test_a_payment_is_recorded_against_the_user(app, factory, admin_auth, member) -> None:
    async with client(app, factory) as http:
        recorded = await http.post(
            "/api/v1/admin/payments",
            headers=admin_auth,
            json={"owner_id": member.id, "amount": "29.00", "reference": "manual-1"},
        )

    # The default method is the enum's own spelling; "MANUAL" used to be a 422.
    assert recorded.status_code == 200, recorded.text
    assert recorded.json()["entitlements"]["can_read"] is True
