"""FastAPI dependencies.

Everything a request needs comes off ``app.state``, populated by the composition
root. Nothing here reaches for a module-level singleton -- besides being harder
to test, ``get_settings()`` reads ``.env`` from disk, which is blocking I/O and
has no business happening inside a request.

**Two transaction dependencies, and the difference is enforced rather than
remembered.** ``ReadDep`` yields a unit of work that always rolls back;
``WriteDep`` yields one that commits on success. A report handed a read-only
transaction is *incapable* of changing the data it reports on, which is a
stronger statement than a handler that happens not to write.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request

from src.api.errors import ApiError, ErrorCode
from src.billing.service import entitlements_of
from src.config.settings import Settings
from src.db.uow import UnitOfWork, UnitOfWorkFactory
from src.domain.entitlements import Entitlements
from src.domain.enums import Language, Role
from src.security import jwt as tokens
from src.trading.closer import Closer
from src.trading.executor import Executor


def get_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


SettingsDep = Annotated[Settings, Depends(get_settings)]


def get_uow_factory(request: Request) -> UnitOfWorkFactory:
    """The factory, or a clean refusal.

    ``create_app`` runs before the database is opened -- it is called from the
    composition root's ``__init__``, in a sync context -- so the factory is
    attached later. A request that arrives in the window between the two gets a
    503 saying the database is not ready, rather than an ``AttributeError``
    rendered as an internal error.
    """
    factory = getattr(request.app.state, "uow", None)
    if factory is None:
        raise ApiError(ErrorCode.INTERNAL_ERROR, status_code=503, reason="database_not_ready")
    return factory


UowFactoryDep = Annotated[UnitOfWorkFactory, Depends(get_uow_factory)]


async def read_only(factory: UowFactoryDep, claims: ClaimsDep) -> AsyncIterator[UnitOfWork]:
    """A transaction that cannot commit, bound to the token's owner."""
    async with factory.for_owner(claims.owner_id).read_only() as uow:
        await _assert_usable(uow, claims)
        yield uow


async def writable(factory: UowFactoryDep, claims: ClaimsDep) -> AsyncIterator[UnitOfWork]:
    """A transaction that commits when the handler returns without raising."""
    async with factory.for_owner(claims.owner_id)() as uow:
        await _assert_usable(uow, claims)
        yield uow


async def _assert_usable(uow: UnitOfWork, claims: tokens.Claims) -> None:
    """A valid token is not enough: the user row decides.

    Suspension, deletion and a Telegram id that no longer matches the row are
    all refusals on every request, not just at sign-in.
    """
    owner = await uow.owners.get(claims.owner_id)
    if owner is None:
        raise ApiError(ErrorCode.UNAUTHENTICATED, reason="user_missing")
    if int(owner.telegram_user_id) != claims.telegram_user_id:
        raise ApiError(ErrorCode.UNAUTHENTICATED, reason="token_does_not_match_user")
    if not owner.is_usable:
        raise ApiError(ErrorCode.NOT_THE_OWNER, reason="user_suspended")


ReadDep = Annotated[UnitOfWork, Depends(read_only)]
WriteDep = Annotated[UnitOfWork, Depends(writable)]


def get_closer(request: Request, claims: ClaimsDep) -> Closer:
    """The tenant's closer, or a clean refusal.

    The supervisor holds one runtime per active tenant. A user whose runtime is
    not running because the subscription expired can still read, but cannot
    close a position; that is the honest capability boundary.
    """
    supervisor = getattr(request.app.state, "tenant_supervisor", None)
    closer = supervisor.closer_for(claims.owner_id) if supervisor is not None else None
    if closer is None:
        # Compatibility for the single-owner tests and operator scripts that
        # attach one closer directly.
        closer = getattr(request.app.state, "closer", None)
    if closer is None:
        raise ApiError(
            ErrorCode.INTERNAL_ERROR,
            status_code=503,
            reason="this tenant has no running exchange runtime",
        )
    return closer


CloserDep = Annotated["Closer", Depends(get_closer)]


def get_executor(request: Request, claims: ClaimsDep) -> Executor:
    supervisor = getattr(request.app.state, "tenant_supervisor", None)
    executor = supervisor.executor_for(claims.owner_id) if supervisor is not None else None
    if executor is None:
        executor = getattr(request.app.state, "executor", None)
    if executor is None:
        raise ApiError(
            ErrorCode.INTERNAL_ERROR,
            status_code=503,
            reason="this tenant has no running exchange runtime",
        )
    return executor


ExecutorDep = Annotated["Executor", Depends(get_executor)]


# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------

_BEARER = "bearer "


def _bearer_token(request: Request) -> str:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith(_BEARER):
        raise ApiError(ErrorCode.UNAUTHENTICATED)
    return header[len(_BEARER) :].strip()


def current_claims(
    request: Request, settings: SettingsDep, factory: UowFactoryDep
) -> tokens.Claims:
    """Verify the bearer token, load the actor, or refuse.

    The token proves the Telegram identity. The database row is the authority on
    whether that identity is still allowed in, what role it has and whether its
    subscription is live. A token minted before a suspension must not survive it.
    """
    secret = settings.jwt_secret
    if secret is None:
        raise ApiError(ErrorCode.INTERNAL_ERROR, status_code=503, reason="jwt_not_configured")

    try:
        claims = tokens.verify(_bearer_token(request), secret=secret.get_secret_value())
    except tokens.TokenError as exc:
        raise ApiError(
            ErrorCode.TOKEN_EXPIRED if exc.reason == "expired" else ErrorCode.UNAUTHENTICATED
        ) from exc

    request.state.owner_id = claims.owner_id
    return claims


ClaimsDep = Annotated[tokens.Claims, Depends(current_claims)]


async def _require_admin(uow: UnitOfWork) -> UnitOfWork:
    """The role is re-read inside the transaction the handler will use.

    Two units of work in one admin request (a read to check the role, a write to
    do the work) is two connections in production and two savepoints in tests --
    and the read one unwinds last, which is how a committed admin write used to
    disappear in the suite. One transaction is both cheaper and honest.
    """
    owner = await uow.owners.get(uow.owner_id)
    if owner is None or owner.role is not Role.ADMIN:
        raise ApiError(ErrorCode.FORBIDDEN, reason="admin_required")
    return uow


async def admin_read(uow: ReadDep) -> UnitOfWork:
    return await _require_admin(uow)


async def admin_write(uow: WriteDep) -> UnitOfWork:
    return await _require_admin(uow)


AdminReadDep = Annotated[UnitOfWork, Depends(admin_read)]
AdminWriteDep = Annotated[UnitOfWork, Depends(admin_write)]


async def current_entitlements(uow: ReadDep) -> Entitlements:
    return await entitlements_of(uow)


EntitlementsDep = Annotated[Entitlements, Depends(current_entitlements)]


async def current_language(request: Request, uow: ReadDep) -> Language:
    """The owner's language, remembered on the request for the error handlers.

    Read from the owner row rather than from ``Accept-Language``: the same person
    reading Persian on a phone configured in English should get Persian, and the
    device is not the authority on that.
    """
    owner = await uow.owners.get(uow.owner_id)
    language = owner.language if owner is not None else Language.FA
    request.state.language = language
    return language


LanguageDep = Annotated[Language, Depends(current_language)]


__all__ = [
    "AdminReadDep",
    "AdminWriteDep",
    "ClaimsDep",
    "CloserDep",
    "EntitlementsDep",
    "ExecutorDep",
    "LanguageDep",
    "ReadDep",
    "SettingsDep",
    "UowFactoryDep",
    "WriteDep",
    "current_claims",
    "current_entitlements",
    "current_language",
    "get_closer",
    "get_executor",
    "get_settings",
    "get_uow_factory",
]
