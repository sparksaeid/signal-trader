"""The per-user Telegram login, without Telegram.

The manager is the one place that holds a live ``TelegramClient`` before a
session exists, so its rules are worth pinning down: a pending login belongs to
the user who started it, expires, runs out of attempts, and never survives a
successful sign-in.

The client is replaced, not the manager: the code under test is the ownership,
expiry and 2FA state machine, and a fake socket would not make that any more
real. ``StringSession.save`` still runs against a real empty ``StringSession``.
"""

from __future__ import annotations

import datetime as dt

import pytest
from telethon.sessions import StringSession

from src.ingestion import login as login_module
from src.ingestion.login import LoginError, TelegramLoginManager

pytestmark = pytest.mark.asyncio


class FakeClient:
    def __init__(self, session: StringSession) -> None:
        self.session = session
        self.connected = False
        self.codes_sent: list[str] = []
        self.signed_in: list[dict[str, str]] = []
        self.disconnected = False

    async def connect(self) -> None:
        self.connected = True

    async def send_code_request(self, phone: str) -> object:
        self.codes_sent.append(phone)
        return type("Sent", (), {"phone_code_hash": "code-hash"})()

    async def sign_in(
        self,
        *,
        phone: str | None = None,
        code: str | None = None,
        phone_code_hash: str | None = None,
        password: str | None = None,
    ) -> None:
        if password is not None:
            self.signed_in.append({"password": password})
            return
        assert code is not None and phone is not None and phone_code_hash is not None
        self.signed_in.append({"code": code})
        if code != "11111":
            raise _WrongCodeError()

    async def disconnect(self) -> None:
        self.disconnected = True


class _WrongCodeError(Exception):
    pass


class _PasswordNeededError(Exception):
    pass


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> list[FakeClient]:
    clients: list[FakeClient] = []

    def factory(session: StringSession, *_args: object, **_kwargs: object) -> FakeClient:
        client = FakeClient(session)
        clients.append(client)
        return client

    monkeypatch.setattr(login_module, "TelegramClient", factory)
    monkeypatch.setattr(login_module, "PhoneCodeInvalidError", _WrongCodeError)
    monkeypatch.setattr(login_module, "SessionPasswordNeededError", _PasswordNeededError)
    return clients


async def test_a_code_signs_in_and_the_pending_login_is_gone(
    settings, fake: list[FakeClient]
) -> None:
    manager = TelegramLoginManager(settings)

    started = await manager.start(owner_id=7, phone="+989121234567")
    assert started.login_id
    assert fake[0].codes_sent == ["+989121234567"]

    result = await manager.verify(
        owner_id=7, login_id=started.login_id, code="11111", password=None
    )
    assert result.status == "CONNECTED"
    assert result.session_string is not None

    with pytest.raises(LoginError) as gone:
        await manager.verify(owner_id=7, login_id=started.login_id, code="11111", password=None)
    assert gone.value.reason == "unknown_login"


async def test_another_user_cannot_use_the_pending_login(settings, fake: list[FakeClient]) -> None:
    manager = TelegramLoginManager(settings)
    started = await manager.start(owner_id=7, phone="+989121234567")

    with pytest.raises(LoginError) as refused:
        await manager.verify(owner_id=8, login_id=started.login_id, code="11111", password=None)
    assert refused.value.reason == "unknown_login"
    assert fake[0].signed_in == []


async def test_an_expired_login_is_refused(settings, fake: list[FakeClient]) -> None:
    manager = TelegramLoginManager(settings)
    started = await manager.start(owner_id=7, phone="+989121234567")
    manager._pending[started.login_id].expires_at = dt.datetime.now(dt.UTC) - dt.timedelta(
        seconds=1
    )

    with pytest.raises(LoginError) as expired:
        await manager.verify(owner_id=7, login_id=started.login_id, code="11111", password=None)
    assert expired.value.reason == "login_expired"
    assert fake[0].connected is True
    assert fake[0].disconnected is True


async def test_attempts_are_bounded(settings, fake: list[FakeClient]) -> None:
    manager = TelegramLoginManager(settings)
    started = await manager.start(owner_id=7, phone="+989121234567")

    for _ in range(login_module.MAX_ATTEMPTS):
        with pytest.raises(LoginError) as wrong:
            await manager.verify(owner_id=7, login_id=started.login_id, code="99999", password=None)
        assert wrong.value.reason == "invalid_code"

    with pytest.raises(LoginError) as exhausted:
        await manager.verify(owner_id=7, login_id=started.login_id, code="99999", password=None)
    assert exhausted.value.reason == "too_many_attempts"


async def test_two_factor_asks_for_the_password_before_succeeding(
    settings, fake: list[FakeClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = TelegramLoginManager(settings)
    started = await manager.start(owner_id=7, phone="+989121234567")

    async def password_required(**_kwargs: str | None) -> None:
        if _kwargs.get("password") is None:
            raise _PasswordNeededError()
        fake[0].signed_in.append({"password": _kwargs["password"]})

    monkeypatch.setattr(fake[0], "sign_in", password_required)

    first = await manager.verify(owner_id=7, login_id=started.login_id, code="11111", password=None)
    assert first.status == "PASSWORD_REQUIRED"

    second = await manager.verify(
        owner_id=7, login_id=started.login_id, code="11111", password="hunter2"
    )
    assert second.status == "CONNECTED"
    assert fake[0].signed_in == [{"password": "hunter2"}]


async def test_starting_again_closes_the_previous_client(settings, fake: list[FakeClient]) -> None:
    manager = TelegramLoginManager(settings)
    await manager.start(owner_id=7, phone="+989121234567")
    await manager.start(owner_id=7, phone="+989121234568")

    assert fake[0].disconnected is True
    assert fake[1].connected is True


async def test_a_phone_number_that_cannot_be_right_is_refused(
    settings, fake: list[FakeClient]
) -> None:
    manager = TelegramLoginManager(settings)
    with pytest.raises(LoginError) as refused:
        await manager.start(owner_id=7, phone="123")
    assert refused.value.reason == "invalid_phone"
    assert fake == []


async def test_a_local_number_without_a_country_code_is_refused(
    settings, fake: list[FakeClient]
) -> None:
    """The regression this test exists for: prepending a plus to 0993... sends
    Telegram a number in no country and the owner sees only 'Telegram error'."""
    manager = TelegramLoginManager(settings)
    with pytest.raises(LoginError) as refused:
        await manager.start(owner_id=7, phone="09933249154")
    assert refused.value.reason == "invalid_phone"
    assert fake == []


async def test_the_international_00_prefix_is_accepted(settings, fake: list[FakeClient]) -> None:
    manager = TelegramLoginManager(settings)
    await manager.start(owner_id=7, phone="00989933249154")
    assert fake[0].codes_sent == ["+989933249154"]
