"""Delivering a notification to the owner's Telegram chat.

Everything venue-specific about sending lives here, so the dispatcher can stay a
loop over rows. That means three translations.

**Telegram's errors into the three the dispatcher understands.** A 429 carries
the number of seconds to wait and is an instruction; being blocked, or a chat
that does not exist, is permanent; a network blip is neither and simply retries.

**HTML that Telegram rejects into text it accepts.** If the message will not
parse -- an unbalanced tag from a payload nobody anticipated -- it is sent again
with the markup stripped rather than retried four times into ``dead``. The owner
gets the sentence; they lose the bold.

**A message longer than Telegram allows into one it allows.** 4096 characters is
the cap, and an exchange error string is exactly the sort of payload that can
approach it. Truncating is not lossy in any way that matters: the first lines
carry the event, the symbol and the trade.
"""

from __future__ import annotations

from collections.abc import Callable

from aiogram import Bot
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramEntityTooLarge,
    TelegramForbiddenError,
    TelegramNotFound,
    TelegramRetryAfter,
    TelegramUnauthorizedError,
)
from aiogram.types import BufferedInputFile, InlineKeyboardMarkup

from src.config.logging import get_logger
from src.domain.enums import Language, NotificationKind
from src.notifications.transport import Delivery, TransportError

log = get_logger(__name__)

#: Telegram's hard limit on a text message.
MAX_LENGTH = 4096

#: What a rejected-markup error says. Matched on the sentence because Telegram
#: returns one error class for every kind of bad request, and the difference
#: between "your HTML is wrong" and "that chat does not exist" is the difference
#: between retrying differently and not retrying at all.
_PARSE_MARKERS = ("can't parse entities", "unsupported start tag", "unclosed")

#: The permanent failure that is not permanent, and the reason this hint exists.
#: Telegram will not let a bot open a conversation, so every notification fails
#: with "chat not found" until the owner has pressed Start on the bot once.
#: Retrying cannot fix it -- a person has to -- but "chat not found" against a
#: chat id that is demonstrably correct reads as a bug in this system, and it is
#: not. Found the first time the dispatcher ran against the real bot.
_NOT_STARTED = "chat not found"
_NOT_STARTED_HINT = (
    "the owner has probably never pressed Start on the bot; Telegram does not "
    "let a bot open a conversation. Press Start, then requeue with "
    "scripts/outbox.py --retry-dead"
)

#: Builds the buttons under a notification, if there are any for its kind.
MarkupFor = Callable[[NotificationKind, dict, Language], InlineKeyboardMarkup | None]


class TelegramTransport:
    """Sends one notification to one chat."""

    def __init__(
        self,
        bot: Bot,
        chat_id: int,
        *,
        markup_for: MarkupFor | None = None,
        disable_notification: bool = False,
    ) -> None:
        self._bot = bot
        self._chat_id = chat_id
        self._markup_for = markup_for
        self._silent = disable_notification

    async def send(self, delivery: Delivery) -> None:
        message = delivery.message
        if len(message.text) > MAX_LENGTH:
            # Markup cannot survive a cut, because the cut lands mid-tag as
            # often as not. Dropping it first is the difference between a long
            # message arriving plain and a long message not arriving.
            message = message.as_plain()
        markup = (
            self._markup_for(delivery.kind, delivery.payload, delivery.language)
            if self._markup_for
            else None
        )
        try:
            await self._send(_truncate(message.text), message.parse_mode, markup)
        except TelegramRetryAfter as exc:
            raise TransportError(
                f"telegram asked for {exc.retry_after}s", retry_after=float(exc.retry_after)
            ) from exc
        except (TelegramForbiddenError, TelegramNotFound, TelegramUnauthorizedError) as exc:
            raise TransportError(_explain(str(exc)), permanent=True) from exc
        except TelegramEntityTooLarge as exc:  # pragma: no cover - guarded by _truncate
            raise TransportError(str(exc), permanent=True) from exc
        except TelegramBadRequest as exc:
            await self._retry_without_markup(delivery, exc)

    async def _retry_without_markup(self, delivery: Delivery, cause: TelegramBadRequest) -> None:
        """One more try, in plain text, if the markup is what was refused."""
        if not any(marker in str(cause).lower() for marker in _PARSE_MARKERS):
            raise TransportError(_explain(str(cause)), permanent=True) from cause

        log.warning(
            "telegram.markup_rejected",
            outbox_id=delivery.id,
            kind=delivery.kind.value,
            error=str(cause),
            detail="resending as plain text",
        )
        plain = delivery.message.as_plain()
        try:
            await self._send(_truncate(plain.text), None, None)
        except Exception as exc:
            raise TransportError(f"plain-text retry also failed: {exc}") from exc

    async def _send(
        self, text: str, parse_mode: str | None, markup: InlineKeyboardMarkup | None
    ) -> None:
        await self._bot.send_message(
            chat_id=self._chat_id,
            text=text,
            parse_mode=parse_mode,
            reply_markup=markup,
            disable_notification=self._silent,
        )


class TelegramFiles:
    """Sends a file to the owner's chat.

    For the reports tab's CSV. The Mini App's button said "ready to download"
    and made no request at all; and a download from inside the Telegram webview
    is not saved on every client, while a link that works without the Mini App's
    header would have to carry a credential in its URL. A document in the bot's
    own chat opens and saves on every Telegram client.
    """

    def __init__(self, bot: Bot, chat_id: int) -> None:
        self._bot = bot
        self._chat_id = chat_id

    async def send_document(
        self, *, filename: str, content: bytes, caption: str | None = None
    ) -> None:
        await self._bot.send_document(
            chat_id=self._chat_id,
            document=BufferedInputFile(content, filename=filename),
            caption=caption,
        )


def _explain(message: str) -> str:
    """Add the cause when the error names a symptom the owner can act on."""
    if _NOT_STARTED in message.lower():
        return f"{message} -- {_NOT_STARTED_HINT}"
    return message


def _truncate(text: str) -> str:
    """Fit inside Telegram's cap, cutting from the end.

    The end is the right place to cut: these messages open with what happened
    and to which symbol, and trail off into detail.
    """
    if len(text) <= MAX_LENGTH:
        return text
    return text[: MAX_LENGTH - 1] + "…"


__all__ = ["MAX_LENGTH", "MarkupFor", "TelegramFiles", "TelegramTransport"]
