"""A Telegram that never leaves the process.

The bot is driven the way Telegram drives it -- a real ``Dispatcher``, real
``Update`` objects, the real routers and the real owner filter -- with the one
thing that would need a network replaced: the session that makes API calls. So a
test asserts on what the bot *would have sent*, having gone through every filter
and every handler on the way.

Not a mock of the bot. A complete implementation of aiogram's session port,
which is the same argument the paper exchange adapter makes.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import AsyncGenerator
from typing import Any

from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.methods import TelegramMethod
from aiogram.types import CallbackQuery, Chat, Message, Update, User

OWNER_ID = 424242
CHAT_ID = 424242

#: A moment inside every synthetic message. Fixed, so nothing in a test depends
#: on when it ran.
WHEN = dt.datetime(2026, 8, 25, 12, 0, tzinfo=dt.UTC)


class RecordingSession(BaseSession):
    """Answers every API call locally and keeps what it was asked to do."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[TelegramMethod[Any]] = []

    async def make_request(
        self,
        bot: Bot,
        method: TelegramMethod[Any],
        timeout: int | None = None,  # noqa: ASYNC109 - aiogram defines this signature
    ) -> Any:
        self.calls.append(method)
        name = type(method).__name__
        if name in ("SendMessage", "EditMessageText"):
            return _message(text=getattr(method, "text", ""), bot=bot)
        return True

    async def stream_content(
        self,
        url: str,
        headers: dict[str, Any] | None = None,
        timeout: int = 30,  # noqa: ASYNC109 - aiogram defines this signature
        chunk_size: int = 65536,
        raise_for_status: bool = True,
    ) -> AsyncGenerator[bytes, None]:
        yield b""

    async def close(self) -> None:
        return None

    # -- what a test asks it -------------------------------------------------

    def named(self, name: str) -> list[TelegramMethod[Any]]:
        return [call for call in self.calls if type(call).__name__ == name]

    @property
    def sent(self) -> list[str]:
        """The text of every message sent or edited, in order."""
        return [
            str(getattr(call, "text", ""))
            for call in self.calls
            if type(call).__name__ in ("SendMessage", "EditMessageText")
        ]

    @property
    def last(self) -> str:
        assert self.sent, "the bot said nothing"
        return self.sent[-1]

    @property
    def markups(self) -> list[Any]:
        return [
            getattr(call, "reply_markup", None)
            for call in self.calls
            if type(call).__name__ in ("SendMessage", "EditMessageText")
        ]

    def buttons(self) -> list[str]:
        """Every callback payload offered by the last message that had buttons."""
        for markup in reversed(self.markups):
            if markup is None:
                continue
            return [
                button.callback_data or ""
                for row in markup.inline_keyboard
                for button in row
                if button.callback_data
            ]
        return []


def make_bot(session: RecordingSession | None = None) -> Bot:
    """A real Bot with a token-shaped token and no way to reach the network."""
    return Bot(token="424242:TEST-TOKEN", session=session or RecordingSession())


def _message(*, text: str, bot: Bot, user_id: int = OWNER_ID) -> Message:
    message = Message(
        message_id=1,
        date=WHEN,
        chat=Chat(id=CHAT_ID, type="private"),
        from_user=User(id=user_id, is_bot=False, first_name="Owner"),
        text=text,
    )
    return message.as_(bot)


def command(text: str, *, user_id: int = OWNER_ID, update_id: int = 1) -> Update:
    """An update carrying one message, as Telegram would deliver it."""
    return Update(
        update_id=update_id,
        message=Message(
            message_id=update_id,
            date=WHEN,
            chat=Chat(id=CHAT_ID, type="private"),
            from_user=User(id=user_id, is_bot=False, first_name="Owner"),
            text=text,
        ),
    )


def tap(data: str, *, user_id: int = OWNER_ID, update_id: int = 1) -> Update:
    """An update carrying one button press."""
    return Update(
        update_id=update_id,
        callback_query=CallbackQuery(
            id=str(update_id),
            from_user=User(id=user_id, is_bot=False, first_name="Owner"),
            chat_instance="test",
            data=data,
            message=Message(
                message_id=update_id,
                date=WHEN,
                chat=Chat(id=CHAT_ID, type="private"),
                from_user=User(id=0, is_bot=True, first_name="Bot"),
                text="the message the button was under",
            ),
        ),
    )


__all__ = [
    "CHAT_ID",
    "OWNER_ID",
    "WHEN",
    "RecordingSession",
    "command",
    "make_bot",
    "tap",
]
