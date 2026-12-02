"""What a handler is given, instead of reaching for a global.

aiogram injects workflow data into handlers by parameter name, so one object
here is passed to every handler as ``ctx``. The alternative -- a module-level
bot, a module-level session factory -- is exactly the pattern that lost the
reference project's proxy configuration on reconnect, and this codebase has a
composition root precisely so that nothing has to.

The closer is optional and that is not laziness. The process starts its API and
its bot even when no exchange account could be started, because those are how an
operator finds out what happened; a bot that refused to answer ``/status``
because trading is down would hide the one fact worth reporting.
"""

from __future__ import annotations

from dataclasses import dataclass

from src.config.logging import get_logger
from src.config.settings import Settings
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import Language
from src.notifications.render import Renderer
from src.trading.closer import Closer

log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class BotContext:
    """Everything the handlers need, constructed once in the composition root."""

    uow: UnitOfWorkFactory
    renderer: Renderer
    settings: Settings
    #: ``None`` when no exchange account started. Commands that read still work.
    closer: Closer | None = None

    async def language(self) -> Language:
        """The owner's language, read fresh.

        A query per command, deliberately. Changing the language in the Mini App
        should take effect on the next message rather than the next restart, and
        this is one indexed row read a handful of times a day.
        """
        async with self.uow.read_only() as uow:
            owner = await uow.owners.get(uow.owner_id)
            return owner.language if owner is not None else Language.FA


__all__ = ["BotContext"]
