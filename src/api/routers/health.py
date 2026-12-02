"""Liveness and readiness.

``/health`` answers "is the process up"; ``/health/ready`` answers "can it do
its job". Kept separate so an orchestrator does not restart a healthy process
that is merely waiting on a dependency.

**Readiness must not lie, and this one did.** Until phase 8 it reported
``database: not wired until phase 1`` and ``exchanges: not wired until phase 2``
-- three phases after both were wired. A probe that answers from a constant is
worse than no probe: it is the thing an operator reads first during an incident,
and it was answering with a comment somebody forgot to delete.

**What it does *not* do is decide whether trading is allowed.** An engaged kill
switch is reported here and does not make the process unready: it is a
deliberate state, the API must stay up so the owner can release it, and a
supervisor that restarted the process for it would be fighting the operator.
Readiness is about capability, not about permission.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import APIRouter, Request, Response, status
from sqlalchemy import text

from src import __version__
from src.api.deps import SettingsDep
from src.config.logging import get_logger
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import HealthStatus

log = get_logger(__name__)

router = APIRouter(tags=["health"])

_STARTED_AT = time.monotonic()

#: A readiness probe that hangs is a readiness probe that gets the process
#: killed by whatever is watching it. One second is generous for a local
#: ``SELECT 1`` and short enough that a wedged database answers "not ready"
#: rather than nothing at all.
_DB_TIMEOUT_SECONDS = 1.0


@router.get("/health")
async def health(settings: SettingsDep) -> dict[str, Any]:
    return {
        "status": "ok",
        "version": __version__,
        "env": settings.app_env,
        "uptime_seconds": round(time.monotonic() - _STARTED_AT, 1),
    }


async def _database(factory: UnitOfWorkFactory | None) -> dict[str, Any]:
    """Can we actually reach the database, right now.

    A round trip rather than "is a factory attached": a pool that exists and
    cannot connect is the exact state this check is for, and it is invisible to
    anything that only looks at configuration.
    """
    if factory is None:
        return {"ok": False, "detail": "not opened yet"}
    try:
        async with asyncio.timeout(_DB_TIMEOUT_SECONDS), factory.read_only() as uow:
            await uow.session.execute(text("SELECT 1"))
    except TimeoutError:
        return {"ok": False, "detail": f"no answer within {_DB_TIMEOUT_SECONDS}s"}
    except Exception as exc:
        # The message may carry the DSN, and the DSN carries a password. The
        # log scrubber knows it; this response does not go through the scrubber,
        # so only the exception type crosses the wire.
        log.warning("health.database_unreachable", error=str(exc))
        return {"ok": False, "detail": type(exc).__name__}
    return {"ok": True}


async def _exchanges(factory: UnitOfWorkFactory | None) -> dict[str, Any]:
    """What the last health check found, per account.

    Read from the rows rather than by calling the venue: this endpoint is polled
    by a container health check, and a probe that made a network request to
    BingX every thirty seconds would be both slow and rate-limited. The
    scheduler does the asking; this reports the answer.
    """
    if factory is None:
        return {"ok": None, "detail": "database not opened yet"}
    try:
        async with factory.read_only() as uow:
            accounts = [
                (account.label, account.health_status)
                for account in await uow.accounts.list_enabled()
            ]
    except Exception as exc:
        return {"ok": None, "detail": type(exc).__name__}

    if not accounts:
        # Not a failure. A box with no account configured is a box that has not
        # been set up yet, and saying "unhealthy" would send an operator looking
        # for a broken venue instead of an empty table.
        return {"ok": None, "detail": "no exchange account configured"}

    unhealthy = [label for label, health in accounts if health is not HealthStatus.HEALTHY]
    return {
        "ok": not unhealthy,
        "accounts": len(accounts),
        "unhealthy": unhealthy,
    }


async def _models(factory: UnitOfWorkFactory | None, settings: Any) -> dict[str, Any]:
    """Is there any model that could read a message.

    **The check that was missing, and the outage it hid.** No LLM key is in
    ``missing_for_full_boot`` -- only the Telegram, JWT and master-key ones are
    -- so a box deployed without ``GROQ_API_KEY`` boots clean, reports ready,
    and refuses every single message with ``no_model``. That refusal is tagged
    ``ParserKind.REGEX``, because the model never ran, and the Mini App
    therefore labelled every card "Pattern". Nothing anywhere said the reason.

    No network call is made. The question is whether anything is *configured*,
    which is answered by a count and a key lookup; whether the provider answers
    today is what the chain's fallback order exists for, and a readiness probe
    that spent money to find out would be billed on every health check.
    """
    owner_models: int | None = None
    try:
        if factory is not None:
            from sqlalchemy import func, select

            from src.db.models.llm import LlmProvider

            async with factory.read_only() as uow:
                owner_models = int(
                    (
                        await uow.session.execute(
                            select(func.count())
                            .select_from(LlmProvider)
                            .where(
                                LlmProvider.owner_id == uow.owner_id,
                                LlmProvider.is_enabled.is_(True),
                            )
                        )
                    ).scalar_one()
                )
    except Exception as exc:  # pragma: no cover - a missing table is a real answer
        log.warning("ready.models_unreadable", error=type(exc).__name__)
        owner_models = None

    try:
        from src.parsing.llm.openai_compat import api_key_for, base_url_for

        base_url_for(settings)
        api_key_for(settings)
        configured = True
    except Exception:
        configured = False

    return {
        "ok": bool(owner_models) or configured,
        "owner_models": owner_models,
        "configured_fallback": configured,
    }


@router.get("/health/ready")
async def ready(request: Request, settings: SettingsDep, response: Response) -> dict[str, Any]:
    missing = settings.missing_for_full_boot()
    factory: UnitOfWorkFactory | None = getattr(request.app.state, "uow", None)

    database = await _database(factory)
    exchanges = await _exchanges(factory)
    models = await _models(factory, settings)

    checks: dict[str, Any] = {
        "config": {"ok": not missing, "missing_env": missing},
        "database": database,
        "exchanges": exchanges,
        "models": models,
        "proxy": {
            "enabled": settings.proxy.enabled,
            "telegram": bool(settings.proxy.for_("telegram")),
            "exchanges": bool(settings.proxy.for_("exchanges")),
            "llm": bool(settings.proxy.for_("llm")),
        },
        "trading": {"live_enabled": settings.trading.live_enabled},
    }

    # Config and the database are the two that decide. An unhealthy venue is
    # reported and does not make the process unready: the other accounts still
    # trade, the owner still needs the app to say why, and restarting would not
    # reach a revoked API key. `models` is reported on the same terms and for
    # the same reason -- with no model nothing new is read, but every open
    # position still needs its stop watched, and taking the process down would
    # stop the one job that cannot wait.
    ok = not missing and bool(database["ok"])
    if not ok:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {"status": "ready" if ok else "not_ready", "checks": checks}
