"""The buttons, and the small typed vocabulary behind them.

Callback data is a 64-byte string that Telegram hands back verbatim, and the
temptation is to parse it by hand -- ``data.split(":")[1]``, and a crash the
first time a symbol contains a colon. aiogram's ``CallbackData`` factory makes
each action a typed object with a prefix, so an unparseable payload is filtered
out before a handler sees it rather than raising inside one.

Two rules the buttons here follow.

**A destructive action carries what it acts on, not where it was shown.** Closing
is ``close:42``, not "the position on the message you tapped". A stale message
that scrolled past three fills ago then closes trade 42 or nothing at all, which
is the correct pair of outcomes.

**Confirmation is asymmetric, exactly as the command line already decided.**
Engaging the kill switch is immediate: asking "are you sure?" in the middle of
whatever made the owner reach for it is the wrong moment for a dialogue.
Releasing it asks, because that one starts trading again.
"""

from __future__ import annotations

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from src.config.settings import Settings
from src.domain.enums import Language, NotificationKind

#: How long a pause lasts, in minutes, and what the button says. Chosen rather
#: than free text because this is answered on a phone, usually in a hurry.
PAUSE_CHOICES: tuple[tuple[int, str, str], ...] = (
    (60, "۱ ساعت", "1 hour"),
    (240, "۴ ساعت", "4 hours"),
    (720, "۱۲ ساعت", "12 hours"),
    (1440, "۲۴ ساعت", "24 hours"),
)

BUTTONS: dict[str, dict[Language, str]] = {
    "open_app": {Language.FA: "📱 باز کردن پنل", Language.EN: "📱 Open panel"},
    "refresh": {Language.FA: "🔄 بروزرسانی", Language.EN: "🔄 Refresh"},
    "close_position": {Language.FA: "❌ بستن پوزیشن", Language.EN: "❌ Close position"},
    "confirm_close": {Language.FA: "✅ بله، ببند", Language.EN: "✅ Yes, close it"},
    "confirm_release": {Language.FA: "▶️ بله، شروع کن", Language.EN: "▶️ Yes, resume"},
    "cancel": {Language.FA: "↩️ بی‌خیال", Language.EN: "↩️ Cancel"},
}


class CloseCb(CallbackData, prefix="close"):
    """Close a position. ``confirmed`` separates the ask from the act."""

    trade_id: int
    confirmed: bool = False


class PauseCb(CallbackData, prefix="pause"):
    """Pause for ``minutes``. Zero means the owner changed their mind."""

    minutes: int


class ReleaseCb(CallbackData, prefix="release"):
    """Release the kill switch. Always confirmed -- it starts trading again."""

    confirmed: bool = False


class RefreshCb(CallbackData, prefix="refresh"):
    """Redraw the status message in place."""


def label(name: str, language: Language) -> str:
    return BUTTONS[name][language]


def web_app_url(settings: Settings) -> str | None:
    """The Mini App's address, if Telegram would accept it.

    Telegram refuses to open a web app over plain HTTP, so in development --
    where the base URL is ``http://localhost:8080`` -- the button is left out
    entirely rather than shown as something that fails when tapped. Phase 8's
    tunnel and real domain are what turn it on.
    """
    url = settings.public_base_url.rstrip("/")
    return url if url.startswith("https://") else None


def main_menu(settings: Settings, language: Language) -> InlineKeyboardMarkup | None:
    """The panel button, when there is a panel to open."""
    url = web_app_url(settings)
    if url is None:
        return None
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=label("open_app", language), web_app=WebAppInfo(url=url))]
        ]
    )


def status_menu(settings: Settings, language: Language) -> InlineKeyboardMarkup:
    """Refresh, and the panel if it exists."""
    rows = [
        [InlineKeyboardButton(text=label("refresh", language), callback_data=RefreshCb().pack())]
    ]
    url = web_app_url(settings)
    if url is not None:
        rows.append(
            [InlineKeyboardButton(text=label("open_app", language), web_app=WebAppInfo(url=url))]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def pause_menu(language: Language) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text=(fa if language is Language.FA else en),
                callback_data=PauseCb(minutes=minutes).pack(),
            )
        ]
        for minutes, fa, en in PAUSE_CHOICES
    ]
    rows.append(
        [
            InlineKeyboardButton(
                text=label("cancel", language), callback_data=PauseCb(minutes=0).pack()
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def release_menu(language: Language) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=label("confirm_release", language),
                    callback_data=ReleaseCb(confirmed=True).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text=label("cancel", language),
                    callback_data=ReleaseCb(confirmed=False).pack(),
                )
            ],
        ]
    )


def close_menu(
    trade_id: int, language: Language, *, confirmed: bool = False
) -> InlineKeyboardMarkup:
    """Either "close this" or "yes, really"."""
    if not confirmed:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=label("close_position", language),
                        callback_data=CloseCb(trade_id=trade_id).pack(),
                    )
                ]
            ]
        )
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=label("confirm_close", language),
                    callback_data=CloseCb(trade_id=trade_id, confirmed=True).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text=label("cancel", language),
                    callback_data=CloseCb(trade_id=0, confirmed=False).pack(),
                )
            ],
        ]
    )


def for_notification(
    kind: NotificationKind, payload: dict, language: Language
) -> InlineKeyboardMarkup | None:
    """The buttons under a notification, if that kind earns any.

    Only the message that says a position now exists gets one, and it is the
    action the owner would otherwise have to open an app for. A close button on
    every fill notification would put a destructive action under a message that
    scrolls -- and the one under "position closed" would close nothing.
    """
    if kind is not NotificationKind.POSITION_OPENED:
        return None
    trade_id = payload.get("trade_id")
    if not isinstance(trade_id, int):
        return None
    return close_menu(trade_id, language)


__all__ = [
    "BUTTONS",
    "PAUSE_CHOICES",
    "CloseCb",
    "PauseCb",
    "RefreshCb",
    "ReleaseCb",
    "close_menu",
    "for_notification",
    "label",
    "main_menu",
    "pause_menu",
    "release_menu",
    "status_menu",
    "web_app_url",
]
