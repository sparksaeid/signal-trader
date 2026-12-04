"""``POST /auth/telegram`` -- the door into the multi-tenant platform.

The signature is verified for any Telegram user. The verified id is then resolved
to a user row, the row's status is checked, a trial is created for a first-time
user, and a short-lived token is issued. The old single-owner comparison against
``OWNER_TELEGRAM_ID`` is gone; a bootstrap admin list replaces it for the first
operators of a fresh deployment.

The refusal is still deliberately uninformative to an unauthenticated caller.
Internally each failure is logged and audited with its reason; the caller gets
one sentence and a correlation id.
"""

from __future__ import annotations

from fastapi import APIRouter, Request, Response

from src.api.deps import ClaimsDep, ReadDep, SettingsDep, UowFactoryDep
from src.api.errors import ApiError, ErrorCode
from src.api.ratelimit import RateLimiter
from src.api.schemas.auth import EntitlementsOut, MeOut, OwnerProfile, Session, SignIn
from src.billing.service import ensure_plans, entitlements_of, start_trial
from src.config.logging import get_logger
from src.db.base import utcnow
from src.db.models.owner import Owner
from src.db.models.risk_profile import RiskProfile
from src.domain.entitlements import Entitlements
from src.domain.enums import AuditActor, Role
from src.domain.templates import CONSERVATIVE, seed_profile
from src.security import jwt as tokens
from src.security.initdata import InitDataError, verify

log = get_logger(__name__)
router = APIRouter(tags=["auth"])

#: Ten attempts a minute per IP. A person opening the app makes one; a person
#: whose connection is flapping makes a handful. Nothing legitimate makes ten.
_LIMITER = RateLimiter(limit=10, window_seconds=60.0)


def _caller(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _profile(owner: Owner) -> OwnerProfile:
    return OwnerProfile(
        id=owner.id,
        telegram_user_id=owner.telegram_user_id,
        first_name=owner.first_name,
        username=owner.username,
        language=owner.language.value,
        timezone=owner.timezone,
        photo_url=owner.photo_url,
        role=owner.role.value,
        status=owner.status.value,
    )


def _entitlements_out(entitlements: Entitlements) -> EntitlementsOut:
    return EntitlementsOut(
        status=entitlements.status.value if entitlements.status else None,
        period_end=entitlements.period_end,
        max_accounts=entitlements.max_accounts,
        max_channels=entitlements.max_channels,
        can_trade=entitlements.can_trade,
        can_read=entitlements.can_read,
        days_remaining=entitlements.days_remaining,
    )


@router.post("/auth/telegram", response_model=Session)
async def sign_in(
    body: SignIn,
    request: Request,
    response: Response,
    settings: SettingsDep,
    factory: UowFactoryDep,
) -> Session:
    caller = _caller(request)
    if (wait := _LIMITER.check(caller)) is not None:
        log.warning("auth.rate_limited", caller=caller, retry_after=wait)
        raise ApiError(
            ErrorCode.RATE_LIMITED,
            headers={"Retry-After": str(int(wait) + 1)},
            retry_after_seconds=wait,
        )

    token_setting = settings.telegram_bot_token
    secret_setting = settings.jwt_secret
    if token_setting is None or secret_setting is None:
        raise ApiError(ErrorCode.INTERNAL_ERROR, status_code=503, reason="auth_not_configured")

    try:
        verified = verify(
            body.init_data,
            bot_token=token_setting.get_secret_value(),
            owner_telegram_id=settings.owner_telegram_id,
            require_owner=False,
        )
    except InitDataError as exc:
        log.warning("auth.refused", reason=exc.reason, caller=caller)
        raise ApiError(ErrorCode.INVALID_INIT_DATA) from exc

    # Resolve or create the identity before opening a tenant-scoped transaction.
    async with factory.unscoped() as uow:
        owner = await uow.owners.ensure(
            verified.user.id,
            first_name=verified.user.first_name,
            username=verified.user.username,
            photo_url=verified.user.photo_url,
        )
        owner_id = int(owner.id)

    async with factory.for_owner(owner_id)() as uow:
        row = await uow.owners.get(owner_id)
        if row is None:  # pragma: no cover - just created above
            raise ApiError(ErrorCode.UNAUTHENTICATED, reason="user_missing")
        if not row.is_usable:
            raise ApiError(ErrorCode.NOT_THE_OWNER, reason="user_suspended")

        row.first_name = verified.user.first_name
        row.username = verified.user.username
        row.photo_url = verified.user.photo_url
        row.last_seen_at = utcnow()

        if settings.is_bootstrap_admin(verified.user.id) and row.role is not Role.ADMIN:
            row.role = Role.ADMIN
            await uow.audit.record(
                actor=AuditActor.SYSTEM,
                actor_owner_id=row.id,
                action="user.promoted_admin",
                entity_type="owner",
                entity_id=row.id,
                after={"telegram_user_id": row.telegram_user_id},
            )

        await uow.defaults.ensure(owner_id)
        # A tenant without a risk profile cannot save the gates sheet: the
        # screen has rules to render but no row to PATCH. Give every new tenant
        # the conservative template on first sign-in, alongside its defaults.
        if await uow.risk_profiles.get_default() is None:
            uow.risk_profiles.add(RiskProfile(**seed_profile(CONSERVATIVE)))
        await ensure_plans(uow)
        await start_trial(uow, owner_id=owner_id, trial_days=settings.trial_days)
        entitlements = await entitlements_of(uow)
        token, claims = tokens.mint(
            owner_id=owner_id,
            telegram_user_id=verified.user.id,
            secret=secret_setting.get_secret_value(),
            ttl_seconds=settings.jwt_ttl_seconds,
            role=row.role.value,
        )
        profile = _profile(row)

    _LIMITER.forget(caller)
    log.info("auth.signed_in", owner_id=profile.id, role=profile.role, jti=claims.token_id)
    response.headers["Cache-Control"] = "no-store"
    return Session(
        token=token,
        expires_at=claims.expires_at,
        owner=profile,
        entitlements=_entitlements_out(entitlements),
    )


@router.post("/auth/refresh", response_model=Session)
async def refresh(
    claims: ClaimsDep,
    response: Response,
    settings: SettingsDep,
    uow: ReadDep,
) -> Session:
    """Slide a still-valid session forward. An expired one must sign in again."""
    secret_setting = settings.jwt_secret
    if secret_setting is None:  # pragma: no cover - the dependency already needed it
        raise ApiError(ErrorCode.INTERNAL_ERROR, status_code=503, reason="auth_not_configured")

    owner = await uow.owners.get(claims.owner_id)
    if owner is None or not owner.is_usable:
        raise ApiError(ErrorCode.NOT_THE_OWNER, reason="user_missing_or_inactive")

    entitlements = await entitlements_of(uow)
    token, fresh = tokens.mint(
        owner_id=claims.owner_id,
        telegram_user_id=claims.telegram_user_id,
        secret=secret_setting.get_secret_value(),
        ttl_seconds=settings.jwt_ttl_seconds,
        role=owner.role.value,
    )
    response.headers["Cache-Control"] = "no-store"
    return Session(
        token=token,
        expires_at=fresh.expires_at,
        owner=_profile(owner),
        entitlements=_entitlements_out(entitlements),
    )


@router.get("/auth/me", response_model=MeOut)
async def me(claims: ClaimsDep, uow: ReadDep) -> MeOut:
    """Who the current token belongs to, plus what they may do now."""
    owner = await uow.owners.get(claims.owner_id)
    if owner is None:
        raise ApiError(ErrorCode.NOT_THE_OWNER, reason="owner_row_missing")
    entitlements = await entitlements_of(uow)
    return MeOut(owner=_profile(owner), entitlements=_entitlements_out(entitlements))


__all__ = ["router"]
