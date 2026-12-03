"""Interactive Telegram login for one user.

A pending login lives in memory for five minutes and is bound to the user who
started it. The code and the 2FA password are used once, never written to the
database and never logged. The only thing that survives is the encrypted
``StringSession`` the API stores after a successful sign-in.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import uuid
from dataclasses import dataclass, field

from telethon import TelegramClient
from telethon.errors import (
    FloodWaitError,
    PasswordHashInvalidError,
    PhoneCodeExpiredError,
    PhoneCodeInvalidError,
    SessionPasswordNeededError,
)
from telethon.sessions import StringSession

from src.config.logging import get_logger
from src.config.settings import Settings
from src.net.http import telethon_proxy

log = get_logger(__name__)

#: A login code has a short life on Telegram's side too; five minutes is enough
#: for a real person and short enough that an abandoned flow is not a socket.
PENDING_TTL_SECONDS = 300
MAX_ATTEMPTS = 5


class LoginError(Exception):
    """A login step failed, with a stable reason for the API to map."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass
class _Pending:
    login_id: str
    owner_id: int
    phone: str
    client: TelegramClient
    phone_code_hash: str
    created_at: dt.datetime
    expires_at: dt.datetime
    attempts: int = 0
    password_required: bool = False
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


@dataclass(frozen=True, slots=True)
class LoginStarted:
    login_id: str
    expires_at: dt.datetime


@dataclass(frozen=True, slots=True)
class LoginResult:
    status: str
    phone: str
    session_string: str | None = None


class TelegramLoginManager:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._pending: dict[str, _Pending] = {}
        self._by_owner: dict[int, str] = {}
        self._lock = asyncio.Lock()

    async def start(self, *, owner_id: int, phone: str) -> LoginStarted:
        phone = _normalize_phone(phone)
        if self._settings.telegram_api_id is None or self._settings.telegram_api_hash is None:
            raise LoginError("telegram_not_configured")

        client = TelegramClient(
            StringSession(),
            self._settings.telegram_api_id,
            self._settings.telegram_api_hash.get_secret_value(),
            proxy=telethon_proxy(self._settings),
        )
        try:
            await client.connect()
            sent = await client.send_code_request(phone)
        except FloodWaitError as exc:
            await _close(client)
            raise LoginError(f"flood_wait_{exc.seconds}") from exc
        except Exception as exc:
            await _close(client)
            log.warning("telegram.login_start_failed", owner_id=owner_id, error=type(exc).__name__)
            raise LoginError("send_code_failed") from exc

        login_id = uuid.uuid4().hex
        now = dt.datetime.now(dt.UTC)
        pending = _Pending(
            login_id=login_id,
            owner_id=owner_id,
            phone=phone,
            client=client,
            phone_code_hash=sent.phone_code_hash,
            created_at=now,
            expires_at=now + dt.timedelta(seconds=PENDING_TTL_SECONDS),
        )

        async with self._lock:
            previous = self._by_owner.get(owner_id)
            if previous:
                old = self._pending.pop(previous, None)
                if old is not None:
                    await _close(old.client)
            self._pending[login_id] = pending
            self._by_owner[owner_id] = login_id

        log.info("telegram.login_started", owner_id=owner_id, expires_at=pending.expires_at)
        return LoginStarted(login_id=login_id, expires_at=pending.expires_at)

    async def verify(
        self, *, owner_id: int, login_id: str, code: str, password: str | None
    ) -> LoginResult:
        pending = await self._get(owner_id, login_id)
        async with pending.lock:
            if dt.datetime.now(dt.UTC) >= pending.expires_at:
                await self._drop(login_id)
                raise LoginError("login_expired")
            if pending.attempts >= MAX_ATTEMPTS:
                await self._drop(login_id)
                raise LoginError("too_many_attempts")
            pending.attempts += 1

            try:
                try:
                    await pending.client.sign_in(
                        phone=pending.phone,
                        code=code,
                        phone_code_hash=pending.phone_code_hash,
                    )
                except SessionPasswordNeededError:
                    pending.password_required = True
                    if not password:
                        return LoginResult(status="PASSWORD_REQUIRED", phone=pending.phone)
                    await pending.client.sign_in(password=password)
            except PhoneCodeInvalidError as exc:
                raise LoginError("invalid_code") from exc
            except PhoneCodeExpiredError as exc:
                await self._drop(login_id)
                raise LoginError("code_expired") from exc
            except PasswordHashInvalidError as exc:
                raise LoginError("invalid_password") from exc
            except FloodWaitError as exc:
                raise LoginError(f"flood_wait_{exc.seconds}") from exc
            except Exception as exc:
                log.warning(
                    "telegram.login_verify_failed", owner_id=owner_id, error=type(exc).__name__
                )
                raise LoginError("sign_in_failed") from exc

            session_string = StringSession.save(pending.client.session)
            await self._drop(login_id)
            log.info("telegram.login_succeeded", owner_id=owner_id)
            return LoginResult(
                status="CONNECTED", phone=pending.phone, session_string=session_string
            )

    async def cancel(self, *, owner_id: int) -> None:
        async with self._lock:
            login_id = self._by_owner.get(owner_id)
        if login_id:
            await self._drop(login_id)

    async def close(self) -> None:
        async with self._lock:
            pending = list(self._pending.values())
            self._pending.clear()
            self._by_owner.clear()
        for item in pending:
            await _close(item.client)

    async def _get(self, owner_id: int, login_id: str) -> _Pending:
        async with self._lock:
            pending = self._pending.get(login_id)
        if pending is None or pending.owner_id != owner_id:
            raise LoginError("unknown_login")
        return pending

    async def _drop(self, login_id: str) -> None:
        async with self._lock:
            pending = self._pending.pop(login_id, None)
            if pending is not None:
                self._by_owner.pop(pending.owner_id, None)
        if pending is not None:
            await _close(pending.client)


def _normalize_phone(value: str) -> str:
    """Telegram wants the international form, and guessing is not allowed.

    A number typed as ``0993...`` looks plausible and is silently wrong once a
    ``+`` is prepended: Telegram answers with an error the owner cannot act on.
    ``00`` is the one local convention that is unambiguous, so it is converted;
    everything else must already start with ``+`` or is refused with a reason
    the UI can explain.
    """
    cleaned = "".join(ch for ch in value.strip() if ch.isdigit() or ch == "+")
    if cleaned.startswith("00"):
        cleaned = "+" + cleaned[2:]
    if cleaned.count("+") != 1 or not cleaned.startswith("+"):
        raise LoginError("invalid_phone")
    digits = cleaned[1:]
    if not digits.isdigit() or not 6 <= len(digits) <= 15:
        raise LoginError("invalid_phone")
    return cleaned


async def _close(client: TelegramClient) -> None:
    try:
        await client.disconnect()
    except Exception as exc:  # pragma: no cover - a broken socket is already gone
        log.debug("telegram.login_close_failed", error=type(exc).__name__)
