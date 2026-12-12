"""``/accounts`` -- the venues, and the key rotation the owner performs alone.

**The order of operations is the whole design.** A new credential is verified
against the venue with a read-only ``fetch_balance`` *before* anything is
written down. Only once the venue has answered does the row change, and only
then does ``key_version`` advance -- and because that version is part of the
encryption AAD, ciphertext written under the old one cannot be replayed under
the new. The old key keeps working the entire time, so a typo cannot take
trading offline.

That sequence is not new here. ``scripts/add_exchange_account.py`` has done it
since phase 2 and this mirrors it deliberately, because a second implementation
of "prove it, then store it" is a second chance to get the order backwards.

**No response on this router ever carries a secret.** Not the key, not a masked
tail of it. ``key_fingerprint`` is a hash the system already keeps in order to
tell two accounts apart, and ``key_version`` is a counter. Four characters of a
real key in a screenshot is four characters more than nobody should have.

**Verification happens on a throwaway adapter.** It is built, started, asked one
question and closed, and the plaintext never touches the ORM object or a log
line -- it exists in this function's frame and inside the ccxt client, which is
exactly where ``open_adapter`` keeps it too.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from fastapi import APIRouter, Request, Response, status
from sqlalchemy import func, select

from src.api.deps import ClaimsDep, ReadDep, SettingsDep, WriteDep
from src.api.errors import ApiError, ErrorCode
from src.api.schemas.accounts import (
    AccountCreate,
    AccountOut,
    AccountUpdate,
    CredentialRequest,
    CredentialVerdict,
)
from src.billing.service import entitlements_of
from src.config.logging import get_logger
from src.config.settings import Settings
from src.db.base import utcnow
from src.db.models.account import ExchangeAccount
from src.db.models.mt5 import Mt5Link
from src.db.models.trade import Trade
from src.db.repositories.accounts import Credentials
from src.domain.enums import (
    AuditActor,
    ExchangeCode,
    HealthStatus,
    Language,
    Mt5ConnectorMode,
    Mt5LinkStatus,
)
from src.runtime.exchanges import build_adapter
from src.security.crypto import SecretBox

log = get_logger(__name__)

router = APIRouter(prefix="/accounts", tags=["accounts"])

#: How far back an account card's sparkline reaches.
TREND_HOURS = 24


def _box(settings: Settings) -> SecretBox:
    if settings.sst_master_key is None:
        raise ApiError(
            ErrorCode.ENCRYPTION_UNAVAILABLE,
            reason="SST_MASTER_KEY is not set, so credentials cannot be encrypted",
        )
    return SecretBox.from_settings_value(settings.sst_master_key.get_secret_value())


async def _wait_for_link(
    probe: Callable[[], Awaitable[Mt5Link | None]],
    *,
    deadline: float,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> tuple[Mt5LinkStatus, str | None]:
    """Wait for the bridge to attach, and stop when it has said why it cannot.

    A ``DEGRADED`` link carrying an error is final for a *new* account: the
    worker has already refused the login, or the host has reported it is full.
    Waiting out the rest of the window only delays the same answer, and the
    current timeout path loses the reason (the owner sees "did not log in").
    """
    status_now = Mt5LinkStatus.PENDING
    last_error: str | None = None
    while time.monotonic() < deadline:
        row = await probe()
        status_now = row.status if row is not None else Mt5LinkStatus.PENDING
        last_error = row.last_error if row is not None else None
        if status_now is Mt5LinkStatus.CONNECTED:
            break
        if status_now is Mt5LinkStatus.DEGRADED and last_error:
            break
        await sleep(3.0)
    return status_now, last_error


def _mt5_failure_messages(last_error: str | None) -> dict[Language, str]:
    """The sentence the Mini App shows when the bridge could not attach.

    ``CONFLICT``'s own message is "this conflicts with the current state",
    which is true of every refusal and sends the owner nowhere. The bridge's
    reason is the actionable part, so it travels in the localized message.
    """
    if last_error == "host_capacity_reached":
        return {
            Language.FA: (
                "ظرفیت ترمینال‌های MT5 روی این سرور پر شده است؛ برای افزودن حساب "
                "جدید باید یکی از حساب‌های میزبان حذف شود یا سرور دیگری اضافه شود."
            ),
            Language.EN: (
                "The MT5 host is at capacity; remove a hosted account or add "
                "another bridge host before adding this one."
            ),
        }
    if last_error:
        return {
            Language.FA: f"ورود به حساب MT5 انجام نشد: {last_error}",
            Language.EN: f"The MT5 account did not log in: {last_error}",
        }
    return {
        Language.FA: "ترمینال MT5 وارد حساب نشد؛ نام سرور و رمز معاملاتی را بررسی کنید.",
        Language.EN: (
            "The MT5 terminal did not log in; check the server name and trading password."
        ),
    }


def _out(account: ExchangeAccount, balance: Any = None, trend: Sequence[Any] = ()) -> AccountOut:
    return AccountOut(
        account_id=int(account.id),
        label=account.label,
        exchange=account.exchange_code,
        environment=account.environment,
        venue_kind=account.venue_kind,
        instrument_kind=account.instrument_kind,
        is_enabled=bool(account.is_enabled),
        priority=account.priority,
        position_mode=account.position_mode,
        margin_mode=account.margin_mode,
        default_leverage=account.default_leverage,
        health=account.health_status,
        health_error=account.health_error,
        last_health_at=account.last_health_at,
        consecutive_failures=account.consecutive_failures,
        key_fingerprint=account.key_fingerprint,
        key_version=account.key_version,
        has_credentials=account.api_key_ct is not None,
        balance_free=balance.free if balance is not None else None,
        balance_total=balance.total if balance is not None else None,
        balance_asset=balance.asset if balance is not None else None,
        balance_at=balance.taken_at if balance is not None else None,
        balance_trend=tuple(trend),
        created_at=account.created_at,
    )


async def prove(
    account: ExchangeAccount, credentials: Credentials, settings: Settings
) -> CredentialVerdict:
    """Ask the venue whether this key works, and close everything behind us.

    Module-level and public so a test can substitute it. That is not a testing
    convenience bolted on: what these endpoints have to get right is the
    *ordering* -- prove, then store, then advance the version -- and a test that
    reaches the real BingX to check the ordering is a test that measures the
    network. Substituting the verdict is what makes both the accepted and the
    refused path assertable, and the refused one is the important one.

    ``fetch_balance`` rather than anything that could place an order: this runs
    on a credential nobody has approved yet, and the only safe question to ask
    with one is a read.

    A refusal is reported with the venue's own sentence. "Incorrect apiKey" and
    "IP not allowed" send an operator to completely different places, and
    paraphrasing them into "verification failed" loses the difference.
    """
    adapter = None
    try:
        adapter = build_adapter(account, credentials, settings)
        await adapter.start()
        balance = await adapter.fetch_balance()
    except Exception as exc:
        return CredentialVerdict(ok=False, detail=f"{type(exc).__name__}: {exc}")
    else:
        return CredentialVerdict(
            ok=True,
            detail=f"reached the account, settling in {balance.settle_asset}",
            balance_usd=str(balance.free + balance.used),
        )
    finally:
        if adapter is not None:
            try:
                await adapter.close()
            except Exception:  # pragma: no cover - a close must not mask a verdict
                log.warning("accounts.verify_close_failed", exc_info=True)


@router.get("", response_model=list[AccountOut])
async def list_accounts(_claims: ClaimsDep, uow: ReadDep) -> list[AccountOut]:
    """Every account, enabled or not.

    Not filtered to enabled: a disabled account is exactly what the owner came
    to this screen to re-enable, and hiding it would make that impossible.
    """
    rows = await uow.accounts.list_all()
    balances = await uow.accounts.latest_balances()
    trends = await uow.accounts.balance_trends(since=utcnow() - dt.timedelta(hours=TREND_HOURS))
    return [
        _out(row, balances.get(int(row.id)), trends.get(int(row.id), ()))
        for row in sorted(rows, key=lambda a: (a.priority, int(a.id)))
    ]


@router.post("", response_model=AccountOut, status_code=status.HTTP_201_CREATED)
async def add_account(
    body: AccountCreate,
    request: Request,
    _claims: ClaimsDep,
    uow: WriteDep,
    settings: SettingsDep,
) -> AccountOut:
    """Add a venue, credentials first-class.

    The row is inserted before the key is encrypted, and that is forced rather
    than chosen: the encryption AAD binds ciphertext to the account id, so the
    id has to exist first. If the venue then refuses the key, the whole
    transaction rolls back and no half-configured account is left behind.
    """
    existing = await uow.accounts.get_by_label(body.label)
    if existing is not None:
        raise ApiError(ErrorCode.CONFLICT, field="label", reason="already in use")
    entitlements = await entitlements_of(uow)
    if len(await uow.accounts.list_all()) >= entitlements.max_accounts:
        raise ApiError(ErrorCode.PLAN_LIMIT_REACHED, reason="max_accounts")

    account = ExchangeAccount(
        owner_id=uow.owner_id,
        label=body.label,
        exchange_code=body.exchange,
        environment=body.environment,
        venue_kind=body.venue_kind,
        is_enabled=True,
        priority=100,
        default_leverage=body.default_leverage,
    )
    if body.position_mode is not None:
        account.position_mode = body.position_mode
    if body.margin_mode is not None:
        account.margin_mode = body.margin_mode

    uow.accounts.add(account)
    await uow.flush()

    if body.exchange is ExchangeCode.MT5:
        # Hosted terminal: the platform owns the login. The password is
        # encrypted with the link row's AAD; the bridge receives it only while
        # provisioning a Wine prefix.
        if not body.login or not body.password or not body.server:
            raise ApiError(ErrorCode.VALIDATION_FAILED, reason="mt5_credentials_required")
        link = Mt5Link(
            owner_id=uow.owner_id,
            exchange_account_id=account.id,
            mode=Mt5ConnectorMode.HOSTED,
            status=Mt5LinkStatus.PENDING,
            login=body.login,
            server=body.server,
        )
        uow.session.add(link)
        await uow.flush()
        link.password_ct = _box(settings).encrypt_mt5_password(
            body.password,
            owner_id=uow.owner_id,
            link_id=link.id,
            key_version=link.key_version,
        )
        account.venue_kind = body.venue_kind
        account.health_status = HealthStatus.UNKNOWN
    elif body.exchange is not ExchangeCode.PAPER:
        if not body.api_key or not body.api_secret:
            raise ApiError(ErrorCode.VALIDATION_FAILED, reason="credentials_required")
        credentials = Credentials(
            api_key=body.api_key, api_secret=body.api_secret, passphrase=body.passphrase
        )
        verdict = await prove(account, credentials, settings)
        if not verdict.ok:
            # Rolled back by the dependency when this raises, so nothing is left
            # half-written. The venue's own words travel with the refusal.
            raise ApiError(ErrorCode.EXCHANGE_ERROR, status_code=400, reason=verdict.detail)
        await uow.accounts.set_credentials(
            account,
            box=_box(settings),
            api_key=body.api_key,
            api_secret=body.api_secret,
            passphrase=body.passphrase,
        )
        account.health_status = HealthStatus.HEALTHY

    await uow.audit.record(
        actor=AuditActor.OWNER,
        action="account.added",
        entity_type="exchange_account",
        entity_id=int(account.id),
        after={"label": account.label, "exchange": account.exchange_code.value},
    )
    await uow.flush()

    if body.exchange is ExchangeCode.MT5:
        # An account is only "added" once the bridge has actually logged the
        # terminal in. The row has to be committed for the agent to see it, so
        # the verification is a wait followed by either the normal response or
        # a compensating delete -- a rejected login leaves nothing behind.
        await uow.commit()
        factory = request.app.state.uow
        deadline = time.monotonic() + 150.0

        async def probe() -> Mt5Link | None:
            async with factory.unscoped() as view:
                return await view.mt5_lookup.by_id(link.id)

        status_now, last_error = await _wait_for_link(probe, deadline=deadline)
        if status_now is not Mt5LinkStatus.CONNECTED:
            async with factory.for_owner(uow.owner_id)() as cleanup:
                stale = await cleanup.accounts.get(int(account.id))
                if stale is not None:
                    await cleanup.session.delete(stale)
            raise ApiError(
                ErrorCode.CONFLICT,
                reason="mt5_not_connected",
                detail=last_error or "the terminal did not log in",
                messages=_mt5_failure_messages(last_error),
            )
        async with factory.for_owner(uow.owner_id).read_only() as fresh:
            saved = await fresh.accounts.get(int(account.id))
            if saved is None:  # pragma: no cover - deleted by another request
                raise ApiError(ErrorCode.NOT_FOUND)
            log.info("api.account_added", label=saved.label, venue=saved.exchange_code.value)
            return _out(saved)

    log.info("api.account_added", label=account.label, venue=account.exchange_code.value)
    return _out(account)


@router.put("/{account_id}/credentials", response_model=CredentialVerdict)
async def replace_credentials(
    account_id: int,
    body: CredentialRequest,
    _claims: ClaimsDep,
    uow: WriteDep,
    settings: SettingsDep,
) -> CredentialVerdict:
    """Rotate a key. Proved against the venue before anything is written.

    The old credential keeps working until this returns, so a mistyped key
    costs a refusal rather than an outage. ``key_version`` advances only on
    success, and because it is part of the AAD the previous ciphertext stops
    being decryptable under it -- an old blob cannot be replayed as the new key.
    """
    account = await uow.accounts.get(account_id)
    if account is None:
        raise ApiError(ErrorCode.NOT_FOUND, resource="account", id=account_id)
    if account.exchange_code is ExchangeCode.PAPER:
        raise ApiError(ErrorCode.UNSUPPORTED, reason="the paper simulator has no credentials")
    if account.exchange_code is ExchangeCode.MT5:
        raise ApiError(ErrorCode.UNSUPPORTED, reason="MT5 accounts authenticate through the bridge")

    candidate = Credentials(
        api_key=body.api_key, api_secret=body.api_secret, passphrase=body.passphrase
    )
    verdict = await prove(account, candidate, settings)
    if not verdict.ok:
        log.warning("api.credential_rejected", account_id=account_id, detail=verdict.detail)
        raise ApiError(ErrorCode.EXCHANGE_ERROR, status_code=400, reason=verdict.detail)

    previous = account.key_fingerprint
    account.key_version += 1
    await uow.accounts.set_credentials(
        account,
        box=_box(settings),
        api_key=body.api_key,
        api_secret=body.api_secret,
        passphrase=body.passphrase,
    )
    account.health_status = HealthStatus.HEALTHY
    account.health_error = None
    account.consecutive_failures = 0

    await uow.audit.record(
        actor=AuditActor.OWNER,
        action="account.credentials_replaced",
        entity_type="exchange_account",
        entity_id=account_id,
        # Fingerprints, never keys -- an audit row is still a row somebody can
        # read, and this one has to survive being read.
        before={"key_fingerprint": previous, "key_version": account.key_version - 1},
        after={"key_fingerprint": account.key_fingerprint, "key_version": account.key_version},
    )
    log.info("api.credentials_replaced", account_id=account_id, version=account.key_version)
    return verdict


@router.post("/{account_id}/test", response_model=CredentialVerdict)
async def test_account(
    account_id: int, _claims: ClaimsDep, uow: WriteDep, settings: SettingsDep
) -> CredentialVerdict:
    """Ask the venue whether the *stored* key still works, and record the answer.

    Writes the result to the row rather than only returning it, so the health
    the dashboard shows and the health this button reports cannot disagree.
    """
    account = await uow.accounts.get(account_id)
    if account is None:
        raise ApiError(ErrorCode.NOT_FOUND, resource="account", id=account_id)

    if account.exchange_code is ExchangeCode.MT5:
        link = await uow.mt5_links.for_account(account.id)
        if link is None:
            return CredentialVerdict(ok=False, detail="no bridge worker has been created yet")
        return CredentialVerdict(
            ok=link.is_online,
            detail=(
                "bridge connected"
                if link.is_online
                else f"bridge status: {link.status.value}"
                + (f" ({link.last_error})" if link.last_error else "")
            ),
        )

    credentials = None
    if account.exchange_code is not ExchangeCode.PAPER:
        try:
            credentials = uow.accounts.credentials(account, box=_box(settings))
        except ValueError as exc:
            raise ApiError(ErrorCode.CONFLICT, account_id=account_id, reason=str(exc)) from exc

    verdict = await prove(account, credentials or Credentials("", ""), settings)
    account.health_status = HealthStatus.HEALTHY if verdict.ok else HealthStatus.UNHEALTHY
    account.health_error = None if verdict.ok else verdict.detail[:2000]
    if verdict.ok:
        account.consecutive_failures = 0
    return verdict


@router.patch("/{account_id}", response_model=AccountOut)
async def update_account(
    account_id: int, body: AccountUpdate, _claims: ClaimsDep, uow: WriteDep
) -> AccountOut:
    """Ordinary settings. Cannot reach a credential, by construction.

    ``position_mode`` is the one that matters: it must match how the venue
    account is actually configured, because an order shaped for one-way is
    rejected outright by a hedge-mode account and the venue's way of saying so
    names a ``PositionSide`` nobody sent.
    """
    account = await uow.accounts.get(account_id)
    if account is None:
        raise ApiError(ErrorCode.NOT_FOUND, resource="account", id=account_id)

    changes: dict[str, Any] = body.model_dump(exclude_unset=True, exclude_none=True)
    before = {key: getattr(account, _COLUMN.get(key, key)) for key in changes}
    for key, value in changes.items():
        setattr(account, _COLUMN.get(key, key), value)

    if changes:
        await uow.audit.record(
            actor=AuditActor.OWNER,
            action="account.updated",
            entity_type="exchange_account",
            entity_id=account_id,
            before={k: str(v) for k, v in before.items()},
            after={k: str(v) for k, v in changes.items()},
        )
        log.info("api.account_updated", account_id=account_id, fields=sorted(changes))

    await uow.flush()
    return _out(account)


#: Wire name -> column, for the handful that differ.
_COLUMN = {"exchange": "exchange_code"}


@router.delete("/{account_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_account(account_id: int, _claims: ClaimsDep, uow: WriteDep) -> Response:
    """Remove an account the owner no longer wants.

    Trades are the account's history and their FK is RESTRICT on purpose; an
    account that has any is refused in words rather than deleted with its
    history or turned into a 500. A fresh MT5 or demo account, which is the
    common case here, deletes cleanly and cascades its bridge link.
    """
    account = await uow.accounts.get(account_id)
    if account is None:
        raise ApiError(ErrorCode.NOT_FOUND)

    trades = await uow.session.scalar(
        select(func.count())
        .select_from(Trade)
        .where(Trade.owner_id == uow.owner_id, Trade.exchange_account_id == account_id)
    )
    if trades:
        raise ApiError(
            ErrorCode.CONFLICT,
            reason="account_has_trades",
            trades=int(trades),
        )

    await uow.audit.record(
        actor=AuditActor.OWNER,
        action="account.deleted",
        entity_type="exchange_account",
        entity_id=account_id,
        before={"label": account.label, "exchange": account.exchange_code.value},
    )
    await uow.session.delete(account)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
