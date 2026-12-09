"""Log text that reached the owner's Telegram, said in words instead.

Both found in the client's chat on 2026-09-13: the planner's English warnings
under a Persian "سفارش ثبت شد", and a trailing rule id ("قاعده: tp2:sl_to_tp1")
under "حد ضرر جابه‌جا شد".
"""

from __future__ import annotations

import pytest

from src.domain.enums import Language, NotificationKind
from src.notifications.render import Renderer, _kill_reason, _trail_rule, _warning

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("raw", "persian"),
    [
        ("leverage capped from 15x to 10x", "اهرم از 15x به 10x محدود شد"),
        (
            "size reduced from 2.145300000000000000 to 1.3375 to fit free margin",
            "حجم از 2.1453 به 1.3375 کم شد تا در مارجین آزاد جا شود",
        ),
        (
            "the signal carries no take-profit; the position runs to its stop",
            "سیگنال حد سود ندارد؛ پوزیشن تا حد ضرر باز می‌ماند",
        ),
        ("2 target(s) merged onto a shared tick", "2 هدف روی یک قیمت یکی شد"),
        (
            "2 target(s) already reached at the entry; dropped",
            "2 هدف قبلاً از ورود گذشته بود؛ حذف شد",
        ),
        (
            "every target is already behind the entry; the position runs to its stop",
            "همه‌ی هدف‌ها از ورود گذشته‌اند؛ پوزیشن تا حد ضرر باز می‌ماند",
        ),
    ],
)
def test_a_planner_warning_is_persian_in_a_persian_chat(raw: str, persian: str) -> None:
    assert _warning(raw, Language.FA.value) == persian


def test_english_keeps_the_planner_sentence() -> None:
    raw = "leverage capped from 15x to 10x"
    assert _warning(raw, Language.EN.value) == raw


def test_an_unknown_warning_passes_through() -> None:
    assert _warning("something new", Language.FA.value) == "something new"


@pytest.mark.parametrize(
    ("rule", "fa", "en"),
    [
        ("tp1:sl_to_entry", "حد ضرر به نقطه‌ی ورود", "stop to entry"),
        ("tp2:sl_to_tp1", "حد ضرر به هدف 1", "stop to target 1"),
    ],
)
def test_a_trailing_rule_is_words(rule: str, fa: str, en: str) -> None:
    assert _trail_rule(rule, Language.FA.value) == fa
    assert _trail_rule(rule, Language.EN.value) == en


@pytest.mark.parametrize(
    ("reason", "fa", "en"),
    [
        ("engaged from the bot", "از ربات", "from the bot"),
        ("engaged from the Mini App", "از پنل", "from the panel"),
        ("engaged from the command line", "از خط فرمان", "from the command line"),
        (
            "critical task keeps failing: protection_watchdog",
            "یک بخش حیاتی ربات پشت سر هم از کار افتاد (protection_watchdog)",
            "a critical part of the bot kept failing (protection_watchdog)",
        ),
        ("spread blew out", "spread blew out", "spread blew out"),
    ],
)
def test_a_kill_reason_is_words(reason: str, fa: str, en: str) -> None:
    """ "دلیل: engaged from the bot" in the Persian `/resume` confirmation,
    2026-09-14. A reason the owner typed is theirs and passes through."""
    assert _kill_reason(reason, Language.FA.value) == fa
    assert _kill_reason(reason, Language.EN.value) == en


def test_the_kill_switch_message_carries_no_english_reason() -> None:
    renderer = Renderer.load(strict=True)
    text = renderer.notification(
        NotificationKind.KILL_SWITCH,
        {"engaged": True, "reason": "engaged from the bot", "by": "owner"},
        language=Language.FA,
    ).text
    assert "engaged from" not in text
    assert "دلیل: از ربات" in text
    assert "توسط: شما" in text


def test_the_rendered_messages_carry_no_raw_ids() -> None:
    renderer = Renderer.load(strict=True)
    trailing = renderer.notification(
        NotificationKind.TRAILING_MOVED,
        {
            "trade_id": 3,
            "symbol": "ETH/USDT:USDT",
            "side": "short",
            "tp_index": 2,
            "from": "2515",
            "to": "2495",
            "rule": "tp2:sl_to_tp1",
        },
        language=Language.FA,
    ).text
    assert "sl_to_tp" not in trailing
    assert "حد ضرر به هدف 1" in trailing

    registered = renderer.notification(
        NotificationKind.ORDERS_REGISTERED,
        {
            "trade_id": 5,
            "symbol": "BTC/USDT:USDT",
            "side": "long",
            "qty": "1.3375",
            "stop": "77135",
            "risk_usd": "310.85",
            "entries": 1,
            "targets": 1,
            "account": "دمو بینگ ایکس",
            "warnings": ["size reduced from 2.1453 to 1.3375 to fit free margin"],
        },
        language=Language.FA,
    ).text
    assert "size reduced" not in registered
    assert "حجم از 2.1453 به 1.3375" in registered
