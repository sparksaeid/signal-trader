"""Shared scaffolding for the Mini App's HTTP tests.

``test_api_auth.py`` proved the door; every test after it needs to be *through*
the door before it can assert anything about a resource. Minting a token
directly rather than posting ``initData`` each time keeps those tests about the
endpoint under test -- a signals test that fails because the HMAC changed is a
test that has stopped saying what it means.

The app is built here too, because ``create_app`` reads the filesystem and must
therefore be called from sync code. Blockbuster enforces that, correctly.
"""

from __future__ import annotations

import httpx
from fastapi import FastAPI
from pydantic import SecretStr

from src.api.app import create_app
from src.config.settings import Settings
from src.db.uow import UnitOfWorkFactory
from src.security import jwt as tokens

BOT_TOKEN = "8830977880:AAExampleTokenForTestsOnlyNotReal"
JWT_SECRET = "a-test-signing-secret-long-enough-to-be-realistic"
OWNER_TG = 8830977880


def api_settings(**overrides: object) -> Settings:
    """A configuration complete enough that `/health/ready` would pass."""
    base: dict[str, object] = {
        "telegram_bot_token": SecretStr(BOT_TOKEN),
        "jwt_secret": SecretStr(JWT_SECRET),
        "owner_telegram_id": OWNER_TG,
        "sst_master_key": SecretStr("z" * 43 + "="),
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def build_app(settings: Settings | None = None) -> FastAPI:
    """Sync, and module-scoped at the call site. See the module docstring."""
    return create_app(settings or api_settings())


def bearer(owner_id: int, *, telegram_user_id: int = OWNER_TG, ttl: int = 900) -> dict[str, str]:
    """An Authorization header for this owner."""
    token, _claims = tokens.mint(
        owner_id=owner_id,
        telegram_user_id=telegram_user_id,
        secret=JWT_SECRET,
        ttl_seconds=ttl,
    )
    return {"Authorization": f"Bearer {token}"}


def client(app: FastAPI, factory: UnitOfWorkFactory | None = None) -> httpx.AsyncClient:
    """An async client speaking ASGI directly.

    Not ``TestClient``: that one drives the app on its own loop in a worker
    thread, so calling it from an async test blocks the test's loop --
    which is the same mistake this codebase refuses everywhere else.

    ``raise_app_exceptions=False`` so an unhandled error arrives as the envelope
    a real client would receive rather than escaping into the test.
    """
    if factory is not None:
        app.state.uow = factory
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://testserver",
    )


__all__ = [
    "BOT_TOKEN",
    "JWT_SECRET",
    "OWNER_TG",
    "api_settings",
    "bearer",
    "build_app",
    "client",
]
