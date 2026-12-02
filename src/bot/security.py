"""Only one person may command this bot.

The bot can engage a kill switch, pause trading and close a live position. A
Telegram bot's username is public and anyone who finds it can send it ``/kill``,
so the filter here is not a convenience -- it is the whole access control model
of the Telegram surface, and it is applied at the router rather than per handler
so that adding a handler cannot forget it.

**Silence rather than a refusal.** A stranger gets no reply at all. "This bot is
private" confirms that the bot is live, is watched, and is worth trying again;
nothing confirms nothing. The attempt is logged, because an attempt is worth
knowing about even when it failed.

**Fail closed.** With no owner configured, nobody passes -- including the owner.
A bot that accepted commands from anyone because a setting was blank would be
the worst possible reading of a missing value.
"""

from __future__ import annotations

from aiogram.filters import BaseFilter
from aiogram.types import CallbackQuery, Message, TelegramObject, User

from src.config.logging import get_logger

log = get_logger(__name__)


class OwnerOnly(BaseFilter):
    """Passes only for the one Telegram user id this system belongs to."""

    def __init__(self, owner_telegram_id: int | None) -> None:
        self.owner_telegram_id = owner_telegram_id

    async def __call__(self, event: TelegramObject) -> bool:
        user = _sender(event)
        if self.owner_telegram_id is None:
            log.warning(
                "bot.no_owner_configured",
                from_id=user.id if user else None,
                detail="OWNER_TELEGRAM_ID is unset; every command is refused",
            )
            return False
        if user is not None and user.id == self.owner_telegram_id:
            return True

        log.warning(
            "bot.stranger",
            from_id=user.id if user else None,
            username=user.username if user else None,
            text=_preview(event),
        )
        return False


def _sender(event: TelegramObject) -> User | None:
    if isinstance(event, Message | CallbackQuery):
        return event.from_user
    return getattr(event, "from_user", None)


def _preview(event: TelegramObject) -> str | None:
    """Enough of the attempt to recognise it, and no more.

    Logged because someone probing the bot is worth seeing; truncated because a
    log line is not a place to copy an arbitrary stranger's text into at length.
    """
    if isinstance(event, Message):
        return (event.text or "")[:64] or None
    if isinstance(event, CallbackQuery):
        return (event.data or "")[:64] or None
    return None


__all__ = ["OwnerOnly"]
