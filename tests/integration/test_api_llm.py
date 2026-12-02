"""``/llm-providers`` -- the models that read the messages, and their order.

The property this router shares with ``/accounts`` is the one worth the most
tests: **no response may carry the API key.** Whole response bodies are scanned
for the secret rather than named fields being checked, because a field nobody
thought of is exactly how this leaks.

The second property is the order. It *is* the setting -- "Gemini, then Groq,
then OpenRouter" is the whole answer to which model reads a message -- so it has
to survive a round trip, and a partial reorder has to be refused rather than
half-applied.
"""

from __future__ import annotations

import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession
from sqlalchemy.orm import sessionmaker

from src.db.models.llm import LlmProvider
from src.db.models.owner import Owner
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import Language
from src.security.crypto import SecretBox, llm_provider_aad
from tests.support.api import OWNER_TG, api_settings, bearer, build_app, client
from tests.support.billing import seed_subscription

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: Must never appear in any response body.
GEMINI_KEY = "AIza-9f2c4a8e1b7d3f6a0c5e-not-real"
GROQ_KEY = "gsk-1a2b3c4d5e6f7a8b9c0d-not-real"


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


@pytest.fixture(autouse=True)
def model_answers(monkeypatch, request) -> list[str]:
    """Adding a model makes one real call to it. Not from the test suite.

    Saving a provider now probes it -- a one-token completion, so a key that
    cannot be used is caught while the owner is still looking at the form rather
    than hours later as every signal being refused. That is a genuine outbound
    request, and without this every test here would take a second to fail
    against Google's edge and would fail differently on a machine with no
    network.

    The default answer is "it worked", because that is the uninteresting case
    for every test about ordering, fingerprints and deletion. A test about the
    check itself marks itself ``refuses`` or ``unreachable``.
    """
    from src.api.routers import llm as router

    calls: list[str] = []
    marker = request.node.get_closest_marker("model_answer")
    verdict = marker.args[0] if marker else "ok"

    async def fake(row, settings, box, *, api_key=None):
        calls.append(row.model)
        if verdict == "refuses":
            return False, "HTTP 401 from https://api.groq.com/openai/v1: invalid api key", False
        if verdict == "unreachable":
            return False, "ReadTimeout: the model did not answer", True
        return True, "the model answered", False

    monkeypatch.setattr(router, "_ask_the_model", fake)
    return calls


async def add(http, auth, **overrides) -> dict:
    body = {
        "label": "Gemini",
        "provider": "gemini",
        "model": "gemini-2.0-flash",
        "api_key": GEMINI_KEY,
    }
    body.update(overrides)
    made = await http.post("/api/v1/llm-providers", headers=auth, json=body)
    assert made.status_code == 201, made.text
    return made.json()


class TestTheKeyNeverComesBack:
    async def test_no_response_contains_the_key_that_was_sent(self, app, factory, auth) -> None:
        """Whole bodies, not named fields.

        The create response, the list, and the row after a rotation. A masked
        tail would fail this too, deliberately: four characters of a real key in
        a screenshot is four characters more than anybody should have.
        """
        async with client(app, factory) as http:
            created = await add(http, auth)
            listed = await http.get("/api/v1/llm-providers", headers=auth)
            rotated = await http.put(
                f"/api/v1/llm-providers/{created['provider_id']}/key",
                headers=auth,
                json={"api_key": GROQ_KEY},
            )

        for body in (str(created), listed.text, rotated.text):
            assert GEMINI_KEY not in body
            assert GROQ_KEY not in body
            # Not even a fragment long enough to be worth having.
            assert GEMINI_KEY[-12:] not in body

    async def test_the_fingerprint_says_a_key_is_set_without_being_one(
        self, app, factory, auth
    ) -> None:
        async with client(app, factory) as http:
            created = await add(http, auth)
            without = await add(
                http, auth, label="Ollama", provider="ollama", model="llama3", api_key=None
            )

        assert created["key_fingerprint"], "a configured key must be visible as configured"
        assert created["key_fingerprint"] not in GEMINI_KEY
        assert without["key_fingerprint"] is None, "a local model has no key to report"

    async def test_the_key_is_encrypted_at_rest_and_bound_to_its_row(
        self, app, factory, auth, session, settings
    ) -> None:
        """The AAD binds the ciphertext to the row and key version.

        Decrypting it under another row's context must fail -- that is what
        stops a ciphertext being moved between rows, and between this table and
        the exchange accounts.
        """
        async with client(app, factory) as http:
            created = await add(http, auth)

        row = (
            await session.execute(
                select(LlmProvider).where(LlmProvider.id == created["provider_id"])
            )
        ).scalar_one()
        box = SecretBox.from_settings_value(settings.sst_master_key.get_secret_value())

        assert row.api_key_ct is not None
        assert GEMINI_KEY.encode() not in row.api_key_ct, "stored as ciphertext, not as bytes"
        assert (
            box.decrypt(row.api_key_ct, aad=llm_provider_aad(int(row.id), int(row.key_version)))
            == GEMINI_KEY
        )

        from src.security.crypto import DecryptionFailedError

        with pytest.raises(DecryptionFailedError):
            box.decrypt(row.api_key_ct, aad=llm_provider_aad(int(row.id) + 1, int(row.key_version)))


class TestTheOrderIsTheSetting:
    async def test_a_new_provider_goes_to_the_end_of_the_chain(self, app, factory, auth) -> None:
        """The end, not the front.

        A newly added provider is the least proven thing in the list. Putting it
        first would move every parse onto an untested key the moment it saved.
        """
        async with client(app, factory) as http:
            first = await add(http, auth, label="Gemini", provider="gemini", model="g-1")
            second = await add(http, auth, label="Groq", provider="groq", model="q-1")
            listed = (await http.get("/api/v1/llm-providers", headers=auth)).json()

        assert [row["provider_id"] for row in listed] == [
            first["provider_id"],
            second["provider_id"],
        ]
        assert second["priority"] > first["priority"]

    async def test_the_owner_can_put_them_in_any_order(self, app, factory, auth) -> None:
        async with client(app, factory) as http:
            first = await add(http, auth, label="Gemini", provider="gemini", model="g-1")
            second = await add(http, auth, label="Groq", provider="groq", model="q-1")

            reordered = await http.post(
                "/api/v1/llm-providers/order",
                headers=auth,
                json={"provider_ids": [second["provider_id"], first["provider_id"]]},
            )
            assert reordered.status_code == 200, reordered.text
            listed = (await http.get("/api/v1/llm-providers", headers=auth)).json()

        assert [row["provider_id"] for row in listed] == [
            second["provider_id"],
            first["provider_id"],
        ], "the order round-trips"

    async def test_a_partial_order_is_refused_rather_than_half_applied(
        self, app, factory, auth
    ) -> None:
        """The ones left out would keep whatever priority they had, and the
        result is an order the owner did not choose and cannot see they have."""
        async with client(app, factory) as http:
            first = await add(http, auth, label="Gemini", provider="gemini", model="g-1")
            await add(http, auth, label="Groq", provider="groq", model="q-1")

            refused = await http.post(
                "/api/v1/llm-providers/order",
                headers=auth,
                json={"provider_ids": [first["provider_id"]]},
            )

        assert refused.status_code == 422, refused.text


class TestTheRest:
    async def test_a_provider_can_be_switched_off_without_being_forgotten(
        self, app, factory, auth
    ) -> None:
        """Disabled is not deleted: an owner turning a provider off during an
        outage should get their key back when they turn it on again."""
        async with client(app, factory) as http:
            created = await add(http, auth)
            off = await http.patch(
                f"/api/v1/llm-providers/{created['provider_id']}",
                headers=auth,
                json={"is_enabled": False},
            )
            assert off.status_code == 200, off.text

        assert off.json()["is_enabled"] is False
        assert off.json()["key_fingerprint"] == created["key_fingerprint"], "the key survives"

    async def test_renaming_does_not_require_the_key_again(self, app, factory, auth) -> None:
        async with client(app, factory) as http:
            created = await add(http, auth)
            renamed = await http.patch(
                f"/api/v1/llm-providers/{created['provider_id']}",
                headers=auth,
                json={"label": "Gemini (paid)"},
            )

        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["label"] == "Gemini (paid)"
        assert renamed.json()["key_fingerprint"] == created["key_fingerprint"]

    async def test_deleting_the_last_one_is_allowed(self, app, factory, auth) -> None:
        """An empty table means "use the configured default", not "stop reading
        messages" -- so emptying the list degrades to what the bot shipped with."""
        async with client(app, factory) as http:
            created = await add(http, auth)
            gone = await http.delete(
                f"/api/v1/llm-providers/{created['provider_id']}", headers=auth
            )
            assert gone.status_code == 204, gone.text
            listed = (await http.get("/api/v1/llm-providers", headers=auth)).json()

        assert listed == []

    async def test_another_owners_provider_is_not_found(self, app, factory, auth) -> None:
        async with client(app, factory) as http:
            missing = await http.patch(
                "/api/v1/llm-providers/999999", headers=auth, json={"label": "x"}
            )
        assert missing.status_code == 404


class TestAModelIsAskedBeforeItIsTrusted:
    """The failure the client actually hit, from the other end.

    They added a provider whose key that address cannot use. Every signal came
    back "the model refused the request", the bot's own working model was never
    tried, and deleting the row was the only way back. Two things were missing:
    the chain never falling through to the configured default, fixed in
    `ProviderChain`, and nobody ever asking the model whether it worked.
    """

    async def test_a_model_that_answers_is_saved_enabled(self, app, factory, auth) -> None:
        async with client(app, factory) as http:
            created = await add(http, auth)

        assert created["is_enabled"] is True
        assert created["last_check_ok"] is True
        assert created["last_check_error"] is None
        assert created["last_checked_at"]

    @pytest.mark.model_answer("refuses")
    async def test_a_model_that_refuses_is_saved_switched_off(self, app, factory, auth) -> None:
        """Saved, not rejected: the owner's typing is not thrown away and the
        reason may be a rate limit that clears. Switched off, so it cannot sit
        at the top of the chain refusing every signal."""
        async with client(app, factory) as http:
            created = await add(http, auth)

        assert created["is_enabled"] is False
        assert created["last_check_ok"] is False
        assert "401" in created["last_check_error"]

    @pytest.mark.model_answer("refuses")
    async def test_the_reason_is_the_providers_own_words(self, app, factory, auth) -> None:
        """ "model not found" and "invalid api key" send the owner to two
        different fields, and only the provider knows which it was."""
        async with client(app, factory) as http:
            created = await add(http, auth)

        assert "invalid api key" in created["last_check_error"]

    @pytest.mark.model_answer("refuses")
    async def test_the_key_is_still_never_echoed_back(self, app, factory, auth) -> None:
        """A probe's error body is shown verbatim, which is new. It must not
        become the hole every other test here exists to hold shut."""
        async with client(app, factory) as http:
            created = await add(http, auth)
            listed = await http.get("/api/v1/llm-providers", headers=auth)

        for body in (str(created), listed.text):
            assert GEMINI_KEY not in body
            assert GEMINI_KEY[-12:] not in body

    async def test_the_owner_can_ask_again_without_retyping_anything(
        self, app, factory, auth, model_answers
    ) -> None:
        """A key blocked from this address today works from another tomorrow."""
        async with client(app, factory) as http:
            created = await add(http, auth)
            checked = await http.post(
                f"/api/v1/llm-providers/{created['provider_id']}/check", headers=auth
            )

        assert checked.status_code == 200, checked.text
        assert checked.json()["ok"] is True
        assert checked.json()["provider"]["provider_id"] == created["provider_id"]
        assert len(model_answers) == 2, "once on save, once on demand"

    @pytest.mark.model_answer("unreachable")
    async def test_waiting_and_retyping_are_told_apart(self, app, factory, auth) -> None:
        """A timeout clears by itself; a rejected key does not. The owner's next
        move is different, so the answer says which."""
        async with client(app, factory) as http:
            created = await add(http, auth)
            checked = await http.post(
                f"/api/v1/llm-providers/{created['provider_id']}/check", headers=auth
            )

        assert checked.json()["retryable"] is True

    async def test_a_check_does_not_switch_a_model_back_on(self, app, factory, auth) -> None:
        """Turning a model back on is the owner's decision. A check run out of
        curiosity must not put it back at the top of the chain."""
        async with client(app, factory) as http:
            created = await add(http, auth)
            await http.patch(
                f"/api/v1/llm-providers/{created['provider_id']}",
                headers=auth,
                json={"is_enabled": False},
            )
            checked = await http.post(
                f"/api/v1/llm-providers/{created['provider_id']}/check", headers=auth
            )

        assert checked.json()["ok"] is True
        assert checked.json()["provider"]["is_enabled"] is False

    async def test_rotating_a_key_checks_the_new_one(
        self, app, factory, auth, model_answers
    ) -> None:
        async with client(app, factory) as http:
            created = await add(http, auth)
            rotated = await http.put(
                f"/api/v1/llm-providers/{created['provider_id']}/key",
                headers=auth,
                json={"api_key": GROQ_KEY},
            )

        assert rotated.json()["last_check_ok"] is True
        assert len(model_answers) == 2, "the moment a key is most likely to be wrong"
