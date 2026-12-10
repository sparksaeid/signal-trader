"""Signing in, end to end, against a real database.

The unit tests prove the HMAC and the token in isolation. This proves the thing
that actually has to hold: that a request carrying a genuine ``initData`` gets a
usable session, that a stranger's does not, and that an endpoint behind the
dependency cannot be reached without one.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import AsyncIterator

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession
from sqlalchemy.orm import sessionmaker

from src.api.app import create_app
from src.api.routers.auth import _LIMITER
from src.config.settings import Settings
from src.db.models.owner import Owner
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import Language
from src.security.initdata import sign
from tests.support.billing import seed_subscription

# The fixtures and the database are pytest-asyncio, and the project pins one
# session event loop (see `asyncio_default_test_loop_scope`). The extra anyio
# marker gave this file a second loop, and CI intermittently failed with
# "Future attached to a different loop" before a single test ran.
pytestmark = [pytest.mark.integration]

BOT_TOKEN = "123456789:AAExampleTokenForTestsOnlyNotReal"
JWT_SECRET = "a-test-signing-secret-long-enough-to-be-realistic"
OWNER_TG = 123456789
STRANGER_TG = 12345678


def init_data(*, user_id: int = OWNER_TG, age_seconds: int = 0, token: str = BOT_TOKEN) -> str:
    moment = dt.datetime.now(dt.UTC) - dt.timedelta(seconds=age_seconds)
    return sign(
        {
            "auth_date": str(int(moment.timestamp())),
            "user": json.dumps(
                {"id": user_id, "first_name": "Saeid", "username": "saeid"},
                separators=(",", ":"),
            ),
        },
        bot_token=token,
    )


def _settings(*, owner_telegram_id: int | None = OWNER_TG) -> Settings:
    return Settings(
        telegram_bot_token=SecretStr(BOT_TOKEN),
        jwt_secret=SecretStr(JWT_SECRET),
        owner_telegram_id=owner_telegram_id,
    )


@pytest.fixture(scope="module")
def apps() -> dict[str, FastAPI]:
    """The apps under test, built once and **outside the event loop**.

    ``create_app`` reads the filesystem -- it discovers the built Mini App bundle
    and warms ``mimetypes`` -- which is deliberate and documented, because doing
    it per request would be blocking I/O in a handler. A sync module-scoped
    fixture is therefore the only correct place to call it from a test, and
    blockbuster is what says so rather than a comment.
    """
    return {
        "normal": create_app(_settings()),
        "no_owner": create_app(_settings(owner_telegram_id=None)),
        "no_database": create_app(_settings()),
    }


@pytest_asyncio.fixture
async def api_owner(session: AsyncSession) -> Owner:
    """An owner row whose Telegram id matches the configured one."""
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
def uow_factory(db_conn: AsyncConnection) -> UnitOfWorkFactory:
    """A root factory whose sessions join the test's rolled-back transaction.

    The real class, not a double: this way the handlers exercise the actual
    commit path, and `join_transaction_mode="create_savepoint"` turns each commit
    into a savepoint release inside a transaction the fixture discards.
    """
    factory = sessionmaker(
        bind=db_conn,
        class_=AsyncSession,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    return UnitOfWorkFactory(factory)


def _client(app: FastAPI) -> httpx.AsyncClient:
    """An async client speaking ASGI directly.

    Not ``TestClient``: that one is synchronous and drives the app on its own
    event loop in a worker thread, so calling it from an async test blocks the
    test's loop -- which blockbuster catches, correctly, as the same class of
    mistake this project refuses everywhere else.

    ``raise_app_exceptions=False`` so an unhandled error becomes the envelope the
    client would really receive, rather than escaping into the test.
    """
    # Cleared wholesale rather than by key: behind ASGITransport there is no
    # client address, so guessing the bucket name is how state leaks between
    # tests and the third one mysteriously starts at 429.
    _LIMITER.reset()
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://testserver",
    )


@pytest_asyncio.fixture
async def client(
    apps: dict[str, FastAPI], uow_factory: UnitOfWorkFactory
) -> AsyncIterator[httpx.AsyncClient]:
    app = apps["normal"]
    app.state.uow = uow_factory
    async with _client(app) as http:
        yield http


# ---------------------------------------------------------------------------
# The happy path
# ---------------------------------------------------------------------------


async def test_a_genuine_sign_in_returns_a_token_and_the_owner(client: httpx.AsyncClient) -> None:
    response = await client.post("/api/v1/auth/telegram", json={"init_data": init_data()})

    assert response.status_code == 200
    body = response.json()
    assert body["token"]
    assert body["expires_at"]
    assert body["owner"]["telegram_user_id"] == OWNER_TG
    # The two preferences every screen needs, from the owner row rather than the
    # device: the same person reading Persian on an English phone gets Persian.
    assert body["owner"]["language"] == "fa"
    assert body["owner"]["timezone"] == "Asia/Tehran"


async def test_the_token_is_never_cached(client: httpx.AsyncClient) -> None:
    """A token in a shared cache is a token in somebody else's browser."""
    response = await client.post("/api/v1/auth/telegram", json={"init_data": init_data()})
    assert response.headers["Cache-Control"] == "no-store"


async def test_the_token_opens_an_authenticated_endpoint(client: httpx.AsyncClient) -> None:
    signed_in = await client.post("/api/v1/auth/telegram", json={"init_data": init_data()})
    token = signed_in.json()["token"]

    me = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["owner"]["telegram_user_id"] == OWNER_TG


async def test_a_valid_token_slides_forward_without_init_data(client: httpx.AsyncClient) -> None:
    """A session left open outlives its initData; the token itself buys the next one.

    Telegram signs initData once, when the panel opens. Before this endpoint a
    Mini App open for fifteen minutes re-signed in with that same string, was
    refused as stale, and showed "that did not load" until it was reopened.
    """
    signed_in = await client.post("/api/v1/auth/telegram", json={"init_data": init_data()})
    token = signed_in.json()["token"]

    refreshed = await client.post(
        "/api/v1/auth/refresh", headers={"Authorization": f"Bearer {token}"}
    )
    assert refreshed.status_code == 200
    body = refreshed.json()
    assert body["token"] and body["token"] != token
    assert body["owner"]["telegram_user_id"] == OWNER_TG
    assert refreshed.headers["Cache-Control"] == "no-store"

    me = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {body['token']}"})
    assert me.status_code == 200


async def test_refresh_needs_a_token(client: httpx.AsyncClient) -> None:
    for headers in (None, {"Authorization": "Bearer nonsense"}):
        response = await client.post("/api/v1/auth/refresh", headers=headers)
        assert response.status_code == 401


async def test_initdata_from_an_hour_ago_still_signs_in(client: httpx.AsyncClient) -> None:
    """A phone that slept through the token's expiry signs in again on its own."""
    response = await client.post(
        "/api/v1/auth/telegram", json={"init_data": init_data(age_seconds=3600)}
    )
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# Refusal
# ---------------------------------------------------------------------------


async def test_a_new_user_is_created_and_signed_in(client: httpx.AsyncClient) -> None:
    """A validly signed payload from a new person creates their own tenant.

    The single-owner gate is gone: the signature proves Telegram issued the
    identity, and the row decides what that identity may do. This is the
    multi-tenant entry point, not a privilege escalation.
    """
    response = await client.post(
        "/api/v1/auth/telegram", json={"init_data": init_data(user_id=STRANGER_TG)}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["owner"]["telegram_user_id"] == STRANGER_TG
    assert body["owner"]["role"] == "user"
    assert body["entitlements"]["can_trade"] is True  # the automatic trial

    # The gates sheet needs a row to PATCH; a new tenant gets the conservative
    # default alongside its trial, not an empty profile list.
    profiles = await client.get(
        "/api/v1/risk-profiles",
        headers={"Authorization": f"Bearer {body['token']}"},
    )
    assert profiles.status_code == 200, profiles.text
    assert any(row["is_default"] for row in profiles.json())


async def test_a_forged_payload_is_refused(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/telegram", json={"init_data": init_data(token="9999:WrongBot")}
    )
    assert response.status_code == 401


async def test_a_stale_payload_is_refused(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/telegram", json={"init_data": init_data(age_seconds=90_000)}
    )
    assert response.status_code == 401


async def test_every_refusal_says_the_same_thing(client: httpx.AsyncClient) -> None:
    """The reason is logged and audited; the caller gets one sentence.

    Telling an unauthenticated caller which check failed is a free hint.
    """
    messages = set()
    for payload in (
        init_data(token="9999:WrongBot"),
        init_data(age_seconds=90_000),
    ):
        refused = await client.post("/api/v1/auth/telegram", json={"init_data": payload})
        messages.add(refused.json()["message"])
    assert len(messages) == 1


async def test_an_endpoint_behind_the_dependency_needs_a_token(client: httpx.AsyncClient) -> None:
    for headers in (
        None,
        {"Authorization": "Bearer nonsense"},
        # A well-formed header with the wrong scheme is still nothing.
        {"Authorization": "Basic abc"},
    ):
        response = await client.get("/api/v1/auth/me", headers=headers)
        assert response.status_code == 401


# ---------------------------------------------------------------------------
# The door
# ---------------------------------------------------------------------------


async def test_repeated_failures_are_rate_limited_with_a_retry_after(
    client: httpx.AsyncClient,
) -> None:
    forged = init_data(token="9999:WrongBot")
    statuses = []
    for _ in range(12):
        attempt = await client.post("/api/v1/auth/telegram", json={"init_data": forged})
        statuses.append(attempt.status_code)
    assert statuses.count(429) >= 1

    limited = await client.post("/api/v1/auth/telegram", json={"init_data": forged})
    assert limited.status_code == 429
    # Without this a client hammers instead of backing off.
    assert int(limited.headers["Retry-After"]) >= 1


async def test_a_success_clears_the_count(client: httpx.AsyncClient) -> None:
    """A flapping connection must not lock the owner out of their own system."""
    forged = init_data(token="9999:WrongBot")
    for _ in range(5):
        await client.post("/api/v1/auth/telegram", json={"init_data": forged})

    good = await client.post("/api/v1/auth/telegram", json={"init_data": init_data()})
    assert good.status_code == 200

    # Five more would have crossed the limit had the success not reset it.
    for _ in range(5):
        again = await client.post("/api/v1/auth/telegram", json={"init_data": forged})
        assert again.status_code == 401


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


async def test_no_configured_owner_still_accepts_a_valid_user(
    apps: dict[str, FastAPI], uow_factory: UnitOfWorkFactory
) -> None:
    """A valid signed user is enough; the legacy owner id is not a gate."""
    app = apps["no_owner"]
    app.state.uow = uow_factory

    async with _client(app) as unconfigured:
        response = await unconfigured.post("/api/v1/auth/telegram", json={"init_data": init_data()})
    assert response.status_code == 200


async def test_a_request_before_the_database_is_open_is_a_503(
    apps: dict[str, FastAPI],
) -> None:
    """``create_app`` runs before the database exists; the window is real.

    Without the guard in ``get_uow_factory`` this is an ``AttributeError``
    rendered as an internal error, which says nothing about what to do.
    """
    app = apps["no_database"]
    assert getattr(app.state, "uow", None) is None

    async with _client(app) as early:
        response = await early.post("/api/v1/auth/telegram", json={"init_data": init_data()})
    assert response.status_code == 503
    assert response.json()["correlation_id"]
