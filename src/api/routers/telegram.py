"""Per-user Telegram login, session status and channel discovery."""

from __future__ import annotations

from fastapi import APIRouter, Request, Response

from src.api.deps import ClaimsDep, ReadDep, SettingsDep, WriteDep
from src.api.errors import ApiError, ErrorCode
from src.api.ratelimit import RateLimiter
from src.api.schemas.telegram import (
    ChannelAdd,
    DialogOut,
    LoginStartOut,
    LoginVerify,
    LoginVerifyOut,
    PhoneStart,
    SessionOut,
)
from src.billing.service import entitlements_of
from src.config.logging import get_logger
from src.db.base import utcnow
from src.db.models.channel import Channel
from src.db.models.telegram import TelegramSession
from src.domain.enums import ChannelKind, ChannelMode, TelegramSessionStatus
from src.ingestion.login import LoginError
from src.security.crypto import SecretBox

log = get_logger(__name__)
router = APIRouter(prefix="/telegram", tags=["telegram"])

_START = RateLimiter(limit=3, window_seconds=600.0)
_VERIFY = RateLimiter(limit=5, window_seconds=600.0)


def _mask(phone: str) -> str:
    if len(phone) <= 5:
        return "***"
    return f"{phone[:3]}***{phone[-3:]}"


def _session_out(row: TelegramSession | None) -> SessionOut:
    if row is None:
        return SessionOut(status=TelegramSessionStatus.REVOKED.value)
    return SessionOut(
        status=row.status.value,
        phone_masked=_mask(row.phone),
        connected_at=row.connected_at,
        last_seen_at=row.last_seen_at,
        last_error=row.last_error,
        is_enabled=row.is_enabled,
    )


@router.post("/login/start", response_model=LoginStartOut)
async def start_login(
    body: PhoneStart,
    request: Request,
    claims: ClaimsDep,
    settings: SettingsDep,
) -> LoginStartOut:
    key = str(claims.owner_id)
    if (wait := _START.check(key)) is not None:
        raise ApiError(
            ErrorCode.RATE_LIMITED,
            headers={"Retry-After": str(int(wait) + 1)},
            retry_after_seconds=wait,
        )
    manager = getattr(request.app.state, "telegram_login", None)
    if manager is None:
        raise ApiError(ErrorCode.INTERNAL_ERROR, status_code=503, reason="telegram_not_configured")
    try:
        started = await manager.start(owner_id=claims.owner_id, phone=body.phone)
    except LoginError as exc:
        raise ApiError(ErrorCode.TELEGRAM_ERROR, reason=exc.reason) from exc
    return LoginStartOut(login_id=started.login_id, expires_at=started.expires_at)


@router.post("/login/verify", response_model=LoginVerifyOut)
async def verify_login(
    body: LoginVerify,
    request: Request,
    claims: ClaimsDep,
    settings: SettingsDep,
    uow: WriteDep,
) -> LoginVerifyOut:
    key = str(claims.owner_id)
    if (wait := _VERIFY.check(key)) is not None:
        raise ApiError(
            ErrorCode.RATE_LIMITED,
            headers={"Retry-After": str(int(wait) + 1)},
            retry_after_seconds=wait,
        )
    manager = getattr(request.app.state, "telegram_login", None)
    if manager is None:
        raise ApiError(ErrorCode.INTERNAL_ERROR, status_code=503, reason="telegram_not_configured")
    try:
        result = await manager.verify(
            owner_id=claims.owner_id,
            login_id=body.login_id,
            code=body.code,
            password=body.password,
        )
    except LoginError as exc:
        raise ApiError(ErrorCode.TELEGRAM_ERROR, reason=exc.reason) from exc

    if result.status == "PASSWORD_REQUIRED":
        return LoginVerifyOut(status="PASSWORD_REQUIRED", phone_masked=_mask(result.phone))
    if result.session_string is None:  # pragma: no cover - success always carries one
        raise ApiError(ErrorCode.INTERNAL_ERROR, reason="missing_session")

    if settings.sst_master_key is None:
        raise ApiError(ErrorCode.ENCRYPTION_UNAVAILABLE, status_code=503)
    box = SecretBox.from_settings_value(settings.sst_master_key.get_secret_value())

    current = await uow.telegram.current()
    if current is not None:
        await uow.telegram.revoke(current)
        await uow.flush()

    row = TelegramSession(
        owner_id=uow.owner_id,
        phone=result.phone,
        session_ct=b"",
        status=TelegramSessionStatus.CONNECTED,
        connected_at=utcnow(),
        last_seen_at=utcnow(),
    )
    uow.session.add(row)
    await uow.flush()
    row.session_ct = box.encrypt_telegram_session(
        result.session_string,
        owner_id=uow.owner_id,
        session_id=row.id,
        key_version=row.key_version,
    )

    supervisor = getattr(request.app.state, "tenant_supervisor", None)
    if supervisor is not None:
        supervisor.wake()
        # The tenant may have been admitted before this session existed. Start
        # its listener now, so the channel picker does not answer 503.
        await supervisor.refresh_listener(uow.owner_id)

    log.info("telegram.session_connected", owner_id=claims.owner_id)
    return LoginVerifyOut(
        status="CONNECTED",
        phone_masked=_mask(result.phone),
        connected_at=row.connected_at,
    )


@router.get("/session", response_model=SessionOut)
async def session(uow: ReadDep) -> SessionOut:
    return _session_out(await uow.telegram.current())


@router.delete("/session", status_code=204)
async def disconnect(request: Request, uow: WriteDep) -> Response:
    row = await uow.telegram.current()
    if row is not None:
        await uow.telegram.revoke(row)
    supervisor = getattr(request.app.state, "tenant_supervisor", None)
    if supervisor is not None:
        supervisor.wake()
    return Response(status_code=204)


@router.get("/channels", response_model=list[DialogOut])
async def channels(request: Request, uow: ReadDep) -> list[DialogOut]:
    supervisor = getattr(request.app.state, "tenant_supervisor", None)
    listener = supervisor.listener_for(uow.owner_id) if supervisor is not None else None
    if listener is None:
        raise ApiError(ErrorCode.CONFLICT, reason="telegram_not_connected")
    dialogs = await listener.list_dialogs()
    out: list[DialogOut] = []
    for item in dialogs:
        existing = await uow.channels.get_by_tg_chat_id(int(item["tg_chat_id"]))
        out.append(
            DialogOut(
                tg_chat_id=int(item["tg_chat_id"]),
                title=item.get("title"),
                username=item.get("username"),
                kind=str(item.get("kind") or "channel"),
                is_private=bool(item.get("is_private")),
                enabled=bool(existing.is_enabled) if existing else False,
                already_added=existing is not None,
            )
        )
    return out


@router.post("/channels", response_model=DialogOut, status_code=201)
async def add_channel(body: ChannelAdd, request: Request, uow: WriteDep) -> DialogOut:
    supervisor = getattr(request.app.state, "tenant_supervisor", None)
    listener = supervisor.listener_for(uow.owner_id) if supervisor is not None else None
    if listener is None:
        raise ApiError(ErrorCode.CONFLICT, reason="telegram_not_connected")

    raw: int | str | None = body.tg_chat_id if body.tg_chat_id is not None else body.username
    if raw is None:
        raise ApiError(ErrorCode.VALIDATION_FAILED, reason="channel_required")
    entitlements = await entitlements_of(uow)
    if len(await uow.channels.list_all()) >= entitlements.max_channels:
        raise ApiError(ErrorCode.PLAN_LIMIT_REACHED, reason="max_channels")
    try:
        resolved = await listener.resolve_channel(raw)
    except Exception as exc:
        raise ApiError(ErrorCode.TELEGRAM_ERROR, reason="channel_not_found") from exc

    existing = await uow.channels.get_by_tg_chat_id(int(resolved["tg_chat_id"]))
    if existing is not None:
        raise ApiError(ErrorCode.CONFLICT, reason="channel_already_added")

    try:
        mode = ChannelMode(body.mode)
    except ValueError as exc:
        raise ApiError(ErrorCode.VALIDATION_FAILED, reason="invalid_mode") from exc
    try:
        kind = ChannelKind(str(resolved.get("kind") or "channel"))
    except ValueError:
        kind = ChannelKind.CHANNEL

    row = Channel(
        owner_id=uow.owner_id,
        tg_chat_id=int(resolved["tg_chat_id"]),
        access_hash=resolved.get("access_hash"),
        username=resolved.get("username"),
        title=resolved.get("title"),
        kind=kind,
        is_private=bool(resolved.get("is_private")),
        mode=mode,
    )
    uow.session.add(row)
    await uow.flush()
    await listener.refresh_watched()

    return DialogOut(
        tg_chat_id=row.tg_chat_id,
        title=row.title,
        username=row.username,
        kind=row.kind.value,
        is_private=row.is_private,
        enabled=row.is_enabled,
        already_added=True,
    )


__all__ = ["router"]
