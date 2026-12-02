"""Building the bot, and the two ways updates reach it.

**Polling in development, a webhook in production.** They differ in one thing
only -- who starts the conversation -- so both end at the same
``Dispatcher.feed_update`` and every handler is unaware of which one it is. The
webhook is mounted on the API that already exists rather than on a second HTTP
server, because the Mini App is served from one origin and adding a port would
mean a second certificate for no reason.

**The owner filter is on the routers, not the handlers.** Registered once, in
one place, so a handler added later cannot forget it. It is the entire access
control model of this surface: a bot's username is public, and this bot can
engage a kill switch and close a live position.

**No default parse mode.** aiogram will happily apply one to every send, and the
plain-text fallback in the transport -- the thing that rescues a message whose
HTML Telegram refused -- would then be parsed as HTML and refused again. Every
send in this codebase states its own parse mode.
"""

from __future__ import annotations

import asyncio
import secrets

from aiogram import Bot, Dispatcher
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.fsm.storage.base import BaseStorage
from aiogram.types import Update
from fastapi import APIRouter, FastAPI, Header, Request, Response

from src.bot.context import BotContext
from src.bot.handlers import callbacks, commands
from src.bot.security import OwnerOnly
from src.config.logging import get_logger
from src.config.settings import Settings
from src.runtime.dns import install_system_resolver

log = get_logger(__name__)

#: Telegram sends this header with every webhook request, echoing the secret
#: given to ``setWebhook``. Without it, anyone who guesses the path can feed the
#: bot updates that claim to be from the owner.
SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"  # noqa: S105 - a header name

#: Where the webhook lives. Under ``/api`` so it shares the prefix the Mini
#: App's own calls use and cannot be caught by the SPA fallback route.
WEBHOOK_PATH = "/api/v1/telegram/webhook"


def build_bot(settings: Settings) -> Bot | None:
    """The Telegram client, through the proxy, or ``None`` if unconfigured.

    ``None`` rather than an exception: a checkout with no bot token should still
    start, still trade, and still write its notifications -- and say once, at
    startup, that nothing will be delivered.
    """
    if settings.telegram_bot_token is None:
        log.warning("bot.disabled", reason="TELEGRAM_BOT_TOKEN is not set")
        return None
    # aiogram builds a bare TCPConnector, which takes aiohttp's default
    # resolver -- c-ares, which cannot reach a DNS server on the VPS. Here
    # rather than only in main() so the operator scripts get it too.
    install_system_resolver()
    proxy = settings.proxy.for_("telegram")
    log.info("bot.session", proxied=bool(proxy))
    return Bot(
        token=settings.telegram_bot_token.get_secret_value(),
        session=AiohttpSession(proxy=proxy),
    )


def build_dispatcher(context: BotContext, *, storage: BaseStorage) -> Dispatcher:
    """Wire the routers, the owner filter and the dependency every handler gets."""
    dispatcher = Dispatcher(storage=storage)
    dispatcher["ctx"] = context

    owner_only = OwnerOnly(context.settings.owner_telegram_id)
    for router in (callbacks.build_router(), commands.build_router()):
        # Callbacks first: `commands.router` ends in a catch-all for anything
        # the owner typed that is not a command, and a router that matches
        # everything must be the last one consulted.
        router.message.filter(owner_only)
        router.callback_query.filter(owner_only)
        dispatcher.include_router(router)

    log.info(
        "bot.dispatcher_built",
        owner_configured=context.settings.owner_telegram_id is not None,
        trading_attached=context.closer is not None,
    )
    return dispatcher


class BotRunner:
    """Long-polling, as a supervised task."""

    def __init__(self, bot: Bot, dispatcher: Dispatcher) -> None:
        self._bot = bot
        self._dispatcher = dispatcher

    async def run(self) -> None:
        # Telegram refuses getUpdates while a webhook is registered, so a
        # process that ran in production once and is now running locally would
        # otherwise poll forever and receive nothing.
        await self._bot.delete_webhook(drop_pending_updates=False)
        log.info("bot.polling")
        try:
            await self._dispatcher.start_polling(
                self._bot,
                # The application owns SIGINT and SIGTERM. aiogram installing
                # its own handlers would mean two things racing to decide what
                # shutdown means, and the one that must win is the one that
                # waits for an in-flight createOrder.
                handle_signals=False,
                allowed_updates=self._dispatcher.resolve_used_update_types(),
            )
        except asyncio.CancelledError:
            log.info("bot.polling_stopped")
            raise

    async def close(self) -> None:
        await self._bot.session.close()


def mount_webhook(app: FastAPI, bot: Bot, dispatcher: Dispatcher, *, secret: str) -> None:
    """Serve updates from the API the Mini App already uses.

    The secret is compared in constant time and the request is rejected without
    a reason on mismatch. This endpoint can engage a kill switch and close a
    position, so an attacker who finds the path learns nothing from being wrong.

    Registering the route after the app was created is fine: the SPA fallback is
    a GET, and Starlette keeps looking when a path matches but the method does
    not.
    """
    router = APIRouter()

    @router.post(WEBHOOK_PATH, include_in_schema=False)
    async def telegram_webhook(
        request: Request,
        x_telegram_bot_api_secret_token: str = Header(default=""),
    ) -> Response:
        if not secrets.compare_digest(x_telegram_bot_api_secret_token, secret):
            log.warning(
                "bot.webhook_rejected", client=request.client.host if request.client else None
            )
            return Response(status_code=403)
        update = Update.model_validate(await request.json(), context={"bot": bot})
        await dispatcher.feed_update(bot, update)
        return Response(status_code=200)

    app.include_router(router)
    log.info("bot.webhook_mounted", path=WEBHOOK_PATH)


async def register_webhook(bot: Bot, *, base_url: str, secret: str) -> None:
    """Tell Telegram where to send updates."""
    url = f"{base_url.rstrip('/')}{WEBHOOK_PATH}"
    await bot.set_webhook(
        url=url,
        secret_token=secret,
        drop_pending_updates=False,
        allowed_updates=["message", "callback_query"],
    )
    log.info("bot.webhook_registered", url=url)


__all__ = [
    "SECRET_HEADER",
    "WEBHOOK_PATH",
    "BotRunner",
    "build_bot",
    "build_dispatcher",
    "mount_webhook",
    "register_webhook",
]
