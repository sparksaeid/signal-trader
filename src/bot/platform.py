"""The bot surface for the multi-tenant platform.

The single-owner bot in :mod:`src.bot.dispatcher` is built around one context
with one unit of work. That is the right shape for ``/status`` reading *the*
account, and the wrong shape once the same bot serves many subscribers.

What every user needs before they have connected anything is the door: a
``/start`` that answers, in their language, with the Mini App button. Trading
commands stay in the Mini App, where every query is already owner-scoped.

The filter is deliberately absent here. A bot username is public, and the only
thing ``/start`` reveals is a public URL.
"""

from __future__ import annotations

from aiogram import Bot, Dispatcher, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from src.bot import keyboards
from src.config.logging import get_logger
from src.config.settings import Settings
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import Language
from src.notifications.render import Renderer

log = get_logger(__name__)


def _language(settings: Settings, code: str | None) -> Language:
    if code and code.lower().startswith("fa"):
        return Language.FA
    if code and code.lower().startswith("en"):
        return Language.EN
    return Language.FA


async def _owner_language(
    root_factory: UnitOfWorkFactory, telegram_user_id: int, fallback: Language
) -> Language:
    try:
        async with root_factory.unscoped() as uow:
            owner = await uow.owners.get_by_telegram_id(telegram_user_id)
            return owner.language if owner is not None else fallback
    except Exception as exc:  # pragma: no cover - the database is down, the bot is not
        log.warning("bot.language_unreadable", error=type(exc).__name__)
        return fallback


def build_platform_dispatcher(
    *,
    settings: Settings,
    root_factory: UnitOfWorkFactory,
    renderer: Renderer,
) -> Dispatcher:
    dispatcher = Dispatcher()
    router = Router(name="platform")

    @router.message(CommandStart())
    async def start(message: Message) -> None:
        language = _language(
            settings, message.from_user.language_code if message.from_user else None
        )
        if message.from_user is not None:
            language = await _owner_language(root_factory, message.from_user.id, language)
        name = message.from_user.first_name if message.from_user else None
        rendered = renderer.message("start", {"name": name}, language=language)
        await message.answer(
            rendered.text,
            parse_mode=rendered.parse_mode,
            reply_markup=keyboards.main_menu(settings, language),
        )

    @router.message(Command("help"))
    async def help_(message: Message) -> None:
        language = _language(
            settings, message.from_user.language_code if message.from_user else None
        )
        rendered = renderer.message("help", {}, language=language)
        await message.answer(rendered.text, parse_mode=rendered.parse_mode)

    @router.message()
    async def anything_else(message: Message) -> None:
        language = _language(
            settings, message.from_user.language_code if message.from_user else None
        )
        rendered = renderer.message("unknown_command", {}, language=language)
        await message.answer(
            rendered.text,
            parse_mode=rendered.parse_mode,
            reply_markup=keyboards.main_menu(settings, language),
        )

    dispatcher.include_router(router)
    return dispatcher


async def run_polling(bot: Bot, dispatcher: Dispatcher) -> None:
    """Poll, with no webhook left behind from an earlier deployment."""
    await bot.delete_webhook(drop_pending_updates=False)
    await dispatcher.start_polling(
        bot, handle_signals=False, allowed_updates=["message", "callback_query"]
    )


__all__ = ["build_platform_dispatcher", "run_polling"]
