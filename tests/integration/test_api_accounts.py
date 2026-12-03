"""``/accounts`` -- and the one property this router exists to hold.

**No response may carry a credential.** Not the key, not a masked tail of it,
not in an error message, not in an audit row. Four characters of a real key in a
screenshot is four characters more than anyone should have, so the tests here
scan whole response bodies for the secret rather than checking named fields --
a field nobody thought of is exactly how this leaks.

The other property is the ordering: prove the key against the venue *before*
writing it down, and advance ``key_version`` only on success. A typo must cost
a refusal, never an outage, because the old key has to keep working until the
new one is known good.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession
from sqlalchemy.orm import sessionmaker

from src.api.schemas.accounts import CredentialVerdict
from src.db.models.account import BalanceSnapshot, ExchangeAccount
from src.db.models.owner import Owner
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import Environment, ExchangeCode, HealthStatus, Language, PositionMode
from src.security.crypto import SecretBox
from tests.support.api import OWNER_TG, api_settings, bearer, build_app, client
from tests.support.billing import seed_subscription

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: A plausible-looking key that must never appear in any response body.
SECRET_KEY = "sk-live-9f2c4a8e1b7d3f6a0c5e"
SECRET_VALUE = "s3cr3t-9f2c4a8e1b7d3f6a0c5e"


@pytest.fixture(scope="module")
def app() -> FastAPI:
    return build_app()


@pytest.fixture(scope="module")
def settings():
    return api_settings()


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


@pytest_asyncio.fixture
async def stored(session: AsyncSession, api_owner: Owner, settings) -> ExchangeAccount:
    """An account whose credentials really are encrypted at rest."""
    from src.db.repositories.accounts import ExchangeAccountRepository

    row = ExchangeAccount(
        owner_id=api_owner.id,
        label="bingx-testnet",
        exchange_code=ExchangeCode.BINGX,
        environment=Environment.TESTNET,
        is_enabled=True,
        priority=1,
        default_leverage=5,
        health_status=HealthStatus.HEALTHY,
    )
    session.add(row)
    await session.flush()

    box = SecretBox.from_settings_value(settings.sst_master_key.get_secret_value())
    repo = ExchangeAccountRepository(session, int(api_owner.id))
    await repo.set_credentials(row, box=box, api_key=SECRET_KEY, api_secret=SECRET_VALUE)
    await session.flush()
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


@pytest.fixture
def venue_says(monkeypatch: pytest.MonkeyPatch):
    """Substitute the venue's verdict.

    What these endpoints must get right is the *ordering* -- prove, then store,
    then advance the version. A test that reaches the real BingX to check that
    is a test that measures the network: it took two and a half seconds per
    case and left the accepted path untestable, because nothing here has a key
    BingX would accept.
    """
    from src.api.routers import accounts as router

    def install(verdict: CredentialVerdict):
        async def fake(_account, _credentials, _settings) -> CredentialVerdict:
            return verdict

        monkeypatch.setattr(router, "prove", fake)

    return install


class TestTheBalanceTrend:
    async def test_the_list_carries_the_stored_samples_oldest_first(
        self, app, factory, auth, stored, session: AsyncSession, api_owner: Owner
    ) -> None:
        """The dashboard card said "no history" on every account while the server
        took a balance sample a minute: nothing ever read them back."""
        now = dt.datetime.now(dt.UTC)
        for minutes_ago, total, asset in (
            (90, "99262", "VST"),
            (60, "99246.16", "VST"),
            (30, "5", "USDT"),  # another asset: not on the same line
            (5, "99225.79", "VST"),
            (60 * 30, "1", "VST"),  # older than the window
        ):
            session.add(
                BalanceSnapshot(
                    owner_id=api_owner.id,
                    exchange_account_id=stored.id,
                    asset=asset,
                    free=Decimal(total),
                    used=Decimal(0),
                    total=Decimal(total),
                    taken_at=now - dt.timedelta(minutes=minutes_ago),
                )
            )
        await session.flush()

        async with client(app, factory) as http:
            body = (await http.get("/api/v1/accounts", headers=auth)).json()

        assert [Decimal(value) for value in body[0]["balance_trend"]] == [
            Decimal("99262"),
            Decimal("99246.16"),
            Decimal("99225.79"),
        ]

    async def test_an_account_with_no_samples_has_an_empty_trend(
        self, app, factory, auth, stored
    ) -> None:
        async with client(app, factory) as http:
            body = (await http.get("/api/v1/accounts", headers=auth)).json()
        assert body[0]["balance_trend"] == []


class TestNothingLeaks:
    async def test_the_list_never_carries_a_key(self, app, factory, auth, stored) -> None:
        """Scanned as raw text, not field by field.

        Checking named fields only proves the fields somebody thought of are
        clean. The whole body is the assertion.
        """
        async with client(app, factory) as http:
            resp = await http.get("/api/v1/accounts", headers=auth)

        assert resp.status_code == 200
        assert SECRET_KEY not in resp.text
        assert SECRET_VALUE not in resp.text
        # Not even a fragment: four characters is enough to confirm a guess.
        assert SECRET_KEY[-4:] not in resp.text

    async def test_it_reports_a_fingerprint_instead(self, app, factory, auth, stored) -> None:
        """A hash the system already keeps so it can tell two accounts apart.

        Enough to confirm a rotation actually changed something; useless to
        anyone who obtains it.
        """
        async with client(app, factory) as http:
            body = (await http.get("/api/v1/accounts", headers=auth)).json()

        account = body[0]
        assert account["key_fingerprint"]
        assert account["key_fingerprint"] not in SECRET_KEY
        assert account["has_credentials"] is True
        assert account["key_version"] == 1

    async def test_the_ciphertext_in_the_database_is_not_the_key(self, session, stored) -> None:
        """The property that makes a stolen pg_dump useless."""
        assert stored.api_key_ct is not None
        assert SECRET_KEY.encode() not in stored.api_key_ct
        assert SECRET_VALUE.encode() not in stored.api_secret_ct


class TestRotation:
    async def test_a_good_key_is_stored_and_the_version_advances(
        self, app, factory, auth, stored, venue_says
    ) -> None:
        """The accepted path, which the real venue could never give us."""
        venue_says(CredentialVerdict(ok=True, detail="reached it", balance_usd="100"))
        before = stored.key_fingerprint

        async with client(app, factory) as http:
            resp = await http.put(
                f"/api/v1/accounts/{int(stored.id)}/credentials",
                headers=auth,
                json={"api_key": "sk-new-key-entirely", "api_secret": "new-secret"},
            )

        assert resp.status_code == 200
        assert resp.json()["ok"] is True

        async with factory.read_only() as uow:
            after = await uow.accounts.get(int(stored.id))
            assert after is not None
            assert after.key_fingerprint != before, "the rotation actually changed the key"
            assert after.key_version == 2, "the version advances only on success"
            assert after.health_status is HealthStatus.HEALTHY

    async def test_a_key_the_venue_refuses_is_not_stored(
        self, app, factory, auth, stored, venue_says
    ) -> None:
        """The whole ordering, in one assertion.

        The old fingerprint and version must both survive a refusal: a typo
        costs a refusal, never an outage, because the old key keeps working
        until the new one is proved good.
        """
        venue_says(CredentialVerdict(ok=False, detail="bingx: Incorrect apiKey"))
        before_fingerprint = stored.key_fingerprint
        before_version = stored.key_version

        async with client(app, factory) as http:
            resp = await http.put(
                f"/api/v1/accounts/{int(stored.id)}/credentials",
                headers=auth,
                json={"api_key": "wrong-key", "api_secret": "wrong-secret"},
            )

        assert resp.status_code == 400
        assert resp.json()["code"] == "exchange_error"

        async with factory.read_only() as uow:
            after = await uow.accounts.get(int(stored.id))
            assert after is not None
            assert after.key_fingerprint == before_fingerprint, "the old key must survive"
            assert after.key_version == before_version, "the version must not advance"

    async def test_the_refusal_carries_the_venue_own_words(
        self, app, factory, auth, stored, venue_says
    ) -> None:
        """ "Incorrect apiKey" and "IP not allowed" send an operator to
        completely different places. Paraphrasing loses that."""
        venue_says(CredentialVerdict(ok=False, detail="bingx: IP not allowed"))
        async with client(app, factory) as http:
            resp = await http.put(
                f"/api/v1/accounts/{int(stored.id)}/credentials",
                headers=auth,
                json={"api_key": "wrong", "api_secret": "wrong"},
            )

        assert "IP not allowed" in resp.json()["detail"]["reason"]

    async def test_a_rejected_key_does_not_appear_in_the_error(
        self, app, factory, auth, stored, venue_says
    ) -> None:
        """The most tempting leak: echoing back what was sent."""
        venue_says(CredentialVerdict(ok=False, detail="bingx: Incorrect apiKey"))
        async with client(app, factory) as http:
            resp = await http.put(
                f"/api/v1/accounts/{int(stored.id)}/credentials",
                headers=auth,
                json={"api_key": SECRET_KEY, "api_secret": SECRET_VALUE},
            )

        assert SECRET_KEY not in resp.text
        assert SECRET_VALUE not in resp.text

    async def test_the_paper_account_has_no_credentials_to_rotate(
        self, app, factory, auth, session, api_owner
    ) -> None:
        paper = ExchangeAccount(
            owner_id=api_owner.id,
            label="paper",
            exchange_code=ExchangeCode.PAPER,
            environment=Environment.PAPER,
            is_enabled=True,
            priority=9,
            default_leverage=5,
        )
        session.add(paper)
        await session.flush()

        async with client(app, factory) as http:
            resp = await http.put(
                f"/api/v1/accounts/{int(paper.id)}/credentials",
                headers=auth,
                json={"api_key": "x", "api_secret": "y"},
            )

        assert resp.status_code == 400
        assert resp.json()["code"] == "unsupported"


class TestSettings:
    async def test_settings_cannot_reach_a_credential(self, app, factory, auth, stored) -> None:
        """Separate endpoints on purpose: mixing them would mean either typing
        a secret to change a leverage default, or a credential path that runs
        when no credential was given."""
        async with client(app, factory) as http:
            resp = await http.patch(
                f"/api/v1/accounts/{int(stored.id)}",
                headers=auth,
                json={"api_key": "sneaky"},
            )

        assert resp.status_code == 422, "extra='forbid' must refuse the field outright"

    async def test_position_mode_can_be_corrected(self, app, factory, auth, stored) -> None:
        """It must match how the venue account is configured: an order shaped
        for one-way is rejected outright by a hedge-mode account."""
        async with client(app, factory) as http:
            body = (
                await http.patch(
                    f"/api/v1/accounts/{int(stored.id)}",
                    headers=auth,
                    json={"position_mode": PositionMode.HEDGE.value},
                )
            ).json()

        assert body["position_mode"] == PositionMode.HEDGE.value

    async def test_disabling_an_account_keeps_it_listed(self, app, factory, auth, stored) -> None:
        """A disabled account is exactly what the owner came here to re-enable."""
        async with client(app, factory) as http:
            await http.patch(
                f"/api/v1/accounts/{int(stored.id)}", headers=auth, json={"is_enabled": False}
            )
            body = (await http.get("/api/v1/accounts", headers=auth)).json()

        assert [a["label"] for a in body] == ["bingx-testnet"]
        assert body[0]["is_enabled"] is False


class TestDeleting:
    async def test_an_account_with_no_trades_is_removed(self, app, factory, auth) -> None:
        async with client(app, factory) as http:
            created = await http.post(
                "/api/v1/accounts",
                headers=auth,
                json={"label": "scratch", "exchange": "paper", "environment": "paper"},
            )
            assert created.status_code == 201, created.text
            account_id = created.json()["account_id"]

            deleted = await http.delete(f"/api/v1/accounts/{account_id}", headers=auth)
            assert deleted.status_code == 204, deleted.text

            listed = await http.get("/api/v1/accounts", headers=auth)
            assert all(row["account_id"] != account_id for row in listed.json())

