"""The trusted Wine bridge API.

The bridge host is the only caller. It authenticates with ``BRIDGE_TOKEN``, not
a user JWT, and it is the only place a hosted MT5 password is ever decrypted.
Every response is ``no-store``.

The bridge runs one worker per account, each in its own Wine prefix. A worker
polls ``/commands`` for its link, executes with the MetaTrader5 API and posts a
result. The core never talks to a terminal directly.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hmac
import time
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Header, Response
from sqlalchemy import select

from src.api.deps import SettingsDep, UowFactoryDep
from src.api.errors import ApiError, ErrorCode
from src.api.schemas.bridge import (
    BridgeAccountOut,
    BridgeCommandOut,
    BridgeCommandsOut,
    BridgeHeartbeatIn,
    BridgeHeartbeatOut,
    BridgeProvisionOut,
    BridgeResultIn,
    BridgeStatusIn,
)
from src.config.logging import get_logger
from src.db.base import utcnow
from src.db.models.account import BalanceSnapshot, ExchangeAccount
from src.db.models.mt5 import Mt5Command, Mt5Event, Mt5Link
from src.domain.enums import (
    HealthStatus,
    Mt5CommandStatus,
    Mt5ConnectorMode,
    Mt5EventKind,
    Mt5LinkStatus,
    VenueKind,
)
from src.security.crypto import DecryptionFailedError, SecretBox

log = get_logger(__name__)
router = APIRouter(prefix="/bridge/v1", tags=["bridge"])


def _authorize(settings: SettingsDep, authorization: str | None) -> None:
    expected = settings.bridge_token
    if expected is None:
        raise ApiError(ErrorCode.INTERNAL_ERROR, status_code=503, reason="bridge_not_configured")
    if not authorization or not authorization.lower().startswith("bearer "):
        raise ApiError(ErrorCode.UNAUTHENTICATED, reason="bridge_token_required")
    given = authorization[7:].strip()
    if not hmac.compare_digest(given, expected.get_secret_value()):
        raise ApiError(ErrorCode.UNAUTHENTICATED, reason="invalid_bridge_token")


def _box(settings: SettingsDep) -> SecretBox:
    if settings.sst_master_key is None:
        raise ApiError(ErrorCode.ENCRYPTION_UNAVAILABLE, status_code=503)
    return SecretBox.from_settings_value(settings.sst_master_key.get_secret_value())


def _account(link: Mt5Link, label: str, environment: str) -> BridgeAccountOut:
    return BridgeAccountOut(
        link_id=link.id,
        account_id=link.exchange_account_id,
        label=label,
        environment=environment,
        login=link.login,
        server=link.server,
        status=link.status.value,
        wine_prefix=link.wine_prefix,
        last_seen_at=link.last_seen_at,
        last_error=link.last_error,
    )


@router.get("/accounts", response_model=list[BridgeAccountOut])
async def accounts(
    settings: SettingsDep,
    factory: UowFactoryDep,
    authorization: str | None = Header(default=None),
) -> list[BridgeAccountOut]:
    _authorize(settings, authorization)
    out: list[BridgeAccountOut] = []
    async with factory.unscoped() as uow:
        rows = await uow.session.execute(
            select(Mt5Link).where(Mt5Link.mode == Mt5ConnectorMode.HOSTED).order_by(Mt5Link.id)
        )
        for link in rows.scalars().all():
            account = await uow.session.get(ExchangeAccount, link.exchange_account_id)
            if account is None:
                continue
            out.append(_account(link, account.label, account.environment.value))
    return out


@router.post("/accounts/{link_id}/provision", response_model=BridgeProvisionOut)
async def provision(
    link_id: int,
    response: Response,
    settings: SettingsDep,
    factory: UowFactoryDep,
    authorization: str | None = Header(default=None),
) -> BridgeProvisionOut:
    _authorize(settings, authorization)
    box = _box(settings)
    async with factory.unscoped() as uow:
        link = await uow.mt5_lookup.by_id(link_id)
        if link is None or link.mode is not Mt5ConnectorMode.HOSTED:
            raise ApiError(ErrorCode.NOT_FOUND, reason="hosted_link_not_found")
        if link.status is Mt5LinkStatus.REVOKED:
            raise ApiError(ErrorCode.FORBIDDEN, reason="link_revoked")
        if link.password_ct is None or link.login is None or link.server is None:
            raise ApiError(ErrorCode.CONFLICT, reason="hosted_link_incomplete")

        account = await uow.session.get(ExchangeAccount, link.exchange_account_id)
        if account is None:
            raise ApiError(ErrorCode.NOT_FOUND, reason="account_missing")

        try:
            password = box.decrypt_mt5_password(
                link.password_ct,
                owner_id=link.owner_id,
                link_id=link.id,
                key_version=link.key_version,
            )
        except DecryptionFailedError as exc:
            raise ApiError(ErrorCode.ENCRYPTION_UNAVAILABLE, status_code=503) from exc

        link.status = Mt5LinkStatus.PROVISIONING
        link.last_error = None
        account.venue_kind = VenueKind.MT5
        log.info("bridge.provisioned", link_id=link.id, account_id=account.id)
        result = BridgeProvisionOut(
            link_id=link.id,
            account_id=account.id,
            label=account.label,
            environment=account.environment.value,
            login=link.login,
            server=link.server,
            password=password,
        )
    response.headers["Cache-Control"] = "no-store"
    return result


@router.post("/accounts/{link_id}/status", response_model=BridgeAccountOut)
async def status(
    link_id: int,
    body: BridgeStatusIn,
    settings: SettingsDep,
    factory: UowFactoryDep,
    authorization: str | None = Header(default=None),
) -> BridgeAccountOut:
    _authorize(settings, authorization)
    try:
        new_status = Mt5LinkStatus(body.status.lower())
    except ValueError as exc:
        raise ApiError(ErrorCode.VALIDATION_FAILED, reason="invalid_status") from exc
    if new_status not in (
        Mt5LinkStatus.PROVISIONING,
        Mt5LinkStatus.CONNECTED,
        Mt5LinkStatus.DEGRADED,
        Mt5LinkStatus.REVOKED,
    ):
        raise ApiError(ErrorCode.VALIDATION_FAILED, reason="status_not_allowed")

    async with factory.unscoped() as uow:
        link = await uow.mt5_lookup.by_id(link_id)
        if link is None:
            raise ApiError(ErrorCode.NOT_FOUND)
        link.status = new_status
        link.last_error = (body.error or "")[:2000] or None
        if body.wine_prefix:
            link.wine_prefix = body.wine_prefix[:256]
        link.last_seen_at = utcnow()
        account = await uow.session.get(ExchangeAccount, link.exchange_account_id)
        if account is None:
            raise ApiError(ErrorCode.NOT_FOUND)
        result = _account(link, account.label, account.environment.value)
    return result


@router.get("/commands", response_model=BridgeCommandsOut)
async def commands(
    link_id: int,
    settings: SettingsDep,
    factory: UowFactoryDep,
    authorization: str | None = Header(default=None),
    wait: int = 25,
) -> BridgeCommandsOut:
    _authorize(settings, authorization)
    deadline = time.monotonic() + min(max(wait, 0), settings.mt5_poll_max_wait_seconds)
    while True:
        async with factory.unscoped() as uow:
            link = await uow.mt5_lookup.by_id(link_id)
            if link is None:
                raise ApiError(ErrorCode.NOT_FOUND)
            pending = (
                (
                    await uow.session.execute(
                        select(Mt5Command)
                        .where(
                            Mt5Command.link_id == link_id,
                            Mt5Command.status == Mt5CommandStatus.PENDING,
                        )
                        .order_by(Mt5Command.seq)
                        .limit(10)
                        .with_for_update(skip_locked=True)
                    )
                )
                .scalars()
                .all()
            )
            now = utcnow()
            out: list[BridgeCommandOut] = []
            for command in pending:
                if command.expires_at is not None and command.expires_at <= now:
                    command.status = Mt5CommandStatus.EXPIRED
                    command.completed_at = now
                    continue
                command.status = Mt5CommandStatus.SENT
                command.sent_at = now
                command.attempts += 1
                out.append(
                    BridgeCommandOut(
                        id=command.command_uid,
                        seq=command.seq,
                        kind=command.kind.value,
                        expires_at=command.expires_at,
                        payload=command.payload,
                    )
                )
            link.last_seen_at = now
            if out:
                return BridgeCommandsOut(commands=out, server_time=now)
        if time.monotonic() >= deadline:
            return BridgeCommandsOut(commands=[], server_time=utcnow())
        await asyncio.sleep(0.5)


@router.post("/results")
async def result(
    body: BridgeResultIn,
    settings: SettingsDep,
    factory: UowFactoryDep,
    authorization: str | None = Header(default=None),
) -> dict[str, bool]:
    _authorize(settings, authorization)
    async with factory.unscoped() as uow:
        command = (
            await uow.session.execute(select(Mt5Command).where(Mt5Command.command_uid == body.id))
        ).scalar_one_or_none()
        if command is None:
            raise ApiError(ErrorCode.NOT_FOUND, reason="unknown_command")
        if command.status in (
            Mt5CommandStatus.OK,
            Mt5CommandStatus.REJECTED,
            Mt5CommandStatus.ERROR,
        ):
            return {"ok": True}
        status = {
            "OK": Mt5CommandStatus.OK,
            "REJECTED": Mt5CommandStatus.REJECTED,
            "ERROR": Mt5CommandStatus.ERROR,
        }.get(body.status.upper(), Mt5CommandStatus.ERROR)
        command.status = status
        command.result = body.model_dump(mode="json")
        command.completed_at = utcnow()
        link = await uow.mt5_lookup.by_id(command.link_id)
        if link is not None:
            link.last_seen_at = utcnow()
            if status in (Mt5CommandStatus.OK, Mt5CommandStatus.REJECTED):
                link.status = Mt5LinkStatus.CONNECTED
    return {"ok": True}


@router.post("/heartbeat", response_model=BridgeHeartbeatOut)
async def heartbeat(
    body: BridgeHeartbeatIn,
    settings: SettingsDep,
    factory: UowFactoryDep,
    authorization: str | None = Header(default=None),
) -> BridgeHeartbeatOut:
    _authorize(settings, authorization)
    async with factory.unscoped() as uow:
        link = await uow.mt5_lookup.by_id(body.link_id)
        if link is None:
            raise ApiError(ErrorCode.NOT_FOUND)
        link.last_seen_at = utcnow()
        link.status = Mt5LinkStatus.CONNECTED if body.terminal_connected else Mt5LinkStatus.DEGRADED
        link.last_error = None if body.terminal_connected else "terminal_disconnected"
        if body.account:
            link.account_snapshot = {**body.account, "positions": body.positions[:200]}
            # The dashboard reads balance_snapshot, not the bridge's mutable
            # snapshot. One sample every five minutes is enough for a curve
            # and keeps a 30s heartbeat from writing 2,880 rows a day.
            try:
                total = Decimal(str(body.account.get("balance")))
            except (InvalidOperation, TypeError):
                total = None
            if total is not None and total.is_finite():
                latest = await uow.session.scalar(
                    select(BalanceSnapshot)
                    .where(BalanceSnapshot.exchange_account_id == link.exchange_account_id)
                    .order_by(BalanceSnapshot.taken_at.desc())
                    .limit(1)
                )
                now = utcnow()
                due = latest is None or now - latest.taken_at >= dt.timedelta(minutes=5)

                def dec(key: str) -> Decimal:
                    try:
                        value = Decimal(str(body.account.get(key, "0")))
                    except (InvalidOperation, TypeError):
                        return Decimal("0")
                    return value if value.is_finite() else Decimal("0")

                equity = body.account.get("equity")
                free = dec("margin_free")
                used = dec("margin_used")
                asset = str(body.account.get("currency") or "USD")
                # A terminal that has just logged in can report a zeroed
                # account for a heartbeat or two before the broker's state
                # arrives. The five-minute throttle then froze that zero on the
                # account card until the next bucket. Within the current bucket,
                # "the sample says zero and the venue says funded" is a
                # correction of that sample, not a new point: overwrite it so
                # the card is truthful and the chart gains no false zero. An
                # older zero is kept as history and a new sample is inserted.
                correcting_zero = latest is not None and not due and latest.total == 0 and total > 0
                if correcting_zero and latest is not None:
                    latest.total = total
                    latest.free = free
                    latest.used = used
                    latest.equity_usd = dec("equity") if equity is not None else None
                    latest.asset = asset
                elif due:
                    uow.session.add(
                        BalanceSnapshot(
                            owner_id=link.owner_id,
                            exchange_account_id=link.exchange_account_id,
                            asset=asset,
                            free=free,
                            used=used,
                            total=total,
                            equity_usd=dec("equity") if equity is not None else None,
                            taken_at=now,
                        )
                    )
        account = await uow.session.get(ExchangeAccount, link.exchange_account_id)
        if account is not None:
            account.health_status = (
                HealthStatus.HEALTHY if body.terminal_connected else HealthStatus.UNHEALTHY
            )
            account.last_health_at = utcnow()
        uow.session.add(
            Mt5Event(
                owner_id=link.owner_id,
                link_id=link.id,
                kind=Mt5EventKind.HEARTBEAT,
                payload={
                    "terminal_connected": body.terminal_connected,
                    "account": body.account,
                    "positions": body.positions[:200],
                },
            )
        )
    return BridgeHeartbeatOut(status="CONNECTED" if body.terminal_connected else "DEGRADED")


__all__ = ["router"]
