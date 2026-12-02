"""Telegram's failures, translated into the three the dispatcher acts on.

Every case here is one the API really produces, and each translates into a
different decision: wait exactly this long, never try again, or back off. Get
the translation wrong and either a message the owner needed is thrown away after
five identical failures, or a message that can never be delivered is retried for
five minutes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
)
from aiogram.methods import SendMessage
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from src.domain.enums import Language, NotificationKind
from src.notifications.render import Rendered
from src.notifications.telegram import MAX_LENGTH, TelegramTransport
from src.notifications.transport import Delivery, TransportError

pytestmark = pytest.mark.unit

METHOD = SendMessage(chat_id=1, text="x")


@dataclass
class StubBot:
    """Just enough Bot for the transport: one method, and what it raises."""

    calls: list[dict[str, Any]] = field(default_factory=list)
    raises: list[Exception] = field(default_factory=list)

    async def send_message(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)
        if self.raises:
            raise self.raises.pop(0)


def delivery(text: str = "<b>Target 1 hit</b>\nBTC/USDT:USDT") -> Delivery:
    return Delivery(
        id=1,
        kind=NotificationKind.TP_HIT,
        payload={"trade_id": 42},
        message=Rendered(text=text),
    )


def transport(bot: StubBot, **kwargs: Any) -> TelegramTransport:
    return TelegramTransport(bot, chat_id=99, **kwargs)  # type: ignore[arg-type]


class TestTheHappyPath:
    async def test_it_sends_the_rendered_message_to_the_owners_chat(self) -> None:
        bot = StubBot()
        await transport(bot).send(delivery())

        assert len(bot.calls) == 1
        assert bot.calls[0]["chat_id"] == 99
        assert bot.calls[0]["parse_mode"] == "HTML"
        assert "Target 1 hit" in bot.calls[0]["text"]

    async def test_a_kind_with_buttons_gets_them(self) -> None:
        markup = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="close", callback_data="close:42")]]
        )
        bot = StubBot()
        seen: list[tuple[NotificationKind, dict]] = []

        def markup_for(
            kind: NotificationKind, payload: dict, language: Language
        ) -> InlineKeyboardMarkup:
            seen.append((kind, payload))
            return markup

        await transport(bot, markup_for=markup_for).send(delivery())

        assert seen == [(NotificationKind.TP_HIT, {"trade_id": 42})]
        assert bot.calls[0]["reply_markup"] is markup


class TestFailures:
    async def test_a_rate_limit_carries_the_wait_it_asked_for(self) -> None:
        bot = StubBot(raises=[TelegramRetryAfter(METHOD, "Too Many Requests", 12)])

        with pytest.raises(TransportError) as caught:
            await transport(bot).send(delivery())

        assert caught.value.retry_after == 12
        assert not caught.value.permanent

    async def test_being_blocked_is_permanent(self) -> None:
        bot = StubBot(raises=[TelegramForbiddenError(METHOD, "bot was blocked by the user")])

        with pytest.raises(TransportError) as caught:
            await transport(bot).send(delivery())

        assert caught.value.permanent

    async def test_a_chat_that_was_never_started_says_why(self) -> None:
        """The permanent failure a person can actually fix.

        Telegram will not let a bot open a conversation, so every notification
        fails with "chat not found" until the owner has pressed Start once.
        Against a chat id that is demonstrably correct, that error reads as a
        bug in this system -- so the message says what it really means. Found
        the first time the dispatcher ran against the real bot.
        """
        bot = StubBot(raises=[TelegramBadRequest(METHOD, "Bad Request: chat not found")])

        with pytest.raises(TransportError) as caught:
            await transport(bot).send(delivery())

        assert caught.value.permanent
        assert "Start" in str(caught.value)
        assert "retry-dead" in str(caught.value)

    async def test_a_network_error_is_neither(self) -> None:
        """A blip should back off, not be given up on and not be timed."""
        bot = StubBot(raises=[TelegramNetworkError(METHOD, "connection reset")])

        with pytest.raises(TelegramNetworkError):
            # Left to the dispatcher's catch-all, which treats it as transient.
            await transport(bot).send(delivery())


class TestMarkupTelegramRefuses:
    async def test_rejected_html_is_resent_as_plain_text(self) -> None:
        """The owner gets the sentence; they lose the bold."""
        bot = StubBot(
            raises=[TelegramBadRequest(METHOD, "Bad Request: can't parse entities at byte 12")]
        )

        await transport(bot).send(delivery())

        assert len(bot.calls) == 2
        second = bot.calls[1]
        assert second["parse_mode"] is None
        assert "<b>" not in second["text"]
        assert "Target 1 hit" in second["text"]

    async def test_a_bad_request_that_is_not_about_markup_is_permanent(self) -> None:
        bot = StubBot(raises=[TelegramBadRequest(METHOD, "Bad Request: chat not found")])

        with pytest.raises(TransportError) as caught:
            await transport(bot).send(delivery())

        assert caught.value.permanent
        assert len(bot.calls) == 1  # not retried

    async def test_a_failed_plain_retry_is_still_worth_retrying_later(self) -> None:
        bot = StubBot(
            raises=[
                TelegramBadRequest(METHOD, "can't parse entities"),
                TelegramNetworkError(METHOD, "connection reset"),
            ]
        )

        with pytest.raises(TransportError) as caught:
            await transport(bot).send(delivery())

        assert not caught.value.permanent


class TestMessagesTooLongToSend:
    async def test_an_oversized_message_is_cut_and_sent_plain(self) -> None:
        """A cut lands mid-tag as often as not, so the markup goes first."""
        bot = StubBot()
        await transport(bot).send(delivery(f"<b>head</b>{'x' * (MAX_LENGTH * 2)}"))

        sent = bot.calls[0]
        assert len(sent["text"]) == MAX_LENGTH
        assert sent["parse_mode"] is None
        assert sent["text"].startswith("head")
        assert sent["text"].endswith("…")
