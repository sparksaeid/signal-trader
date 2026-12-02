"""Stage one: what reaches the model, and what must never be dropped.

The two failure directions are not symmetric, and the tests reflect that. A
message wrongly passed costs a fraction of a cent. A message wrongly dropped is
a trade that never happens and that nothing downstream will ever know about --
so the recall tests below are the important ones, and every string in them was
posted by a real channel.
"""

from __future__ import annotations

import pytest

from src.parsing.prefilter import looks_like_signal

# --- real open signals, in each of the three layouts the corpus uses ---------

SIGNALS = [
    # label-above-value, market entry
    "ACE\nشورت\nمارکت\nاهرم 25\nکراس\n13 درصد از سرمایه \nاستاپ \n0.30\nتیپی\n0.20",
    # label-above-value, limit entry, targets before the stop
    "HBAR \nشورت\nلیمیت\n0.0848\n\nتیپی\n0.073\nاستاپ \n0.08745\n\nاهرم 75 \nکراس",
    # sentence form
    "📉رمزارز RIVER\n15min\n\nبا لوریج 3 و در نقطه 2.5305 پوزیشن شورت باز کنید.\n\n"
    "🎯تارگت:\n2.3263-2.1221\n❌استاپ\n2.7347",
    # inline indexed labels
    "CYS\n\n🟢LONG \n\nLeverage:  10×  \n\nEntry1:  0.58 \nEntry2:  0.56\n\n"
    "Tp1:  0.60\nTp2:  0.63\n\nSl 0.54",
    # unlabelled first entry, indexed second
    "1000RATS\n\nLONG\n0.04112✅\n\nEntry 2 \n0.03962\n\nTp\n0.04145✅\n\nSl⭕️\n\n0.03907",
    # English, prose, no channel format at all
    "Going long SOL between 142.30 and 143.10, stop 138.75, targets 148 and 152.40, 5x.",
]

# --- messages that must not cost a model call --------------------------------

NOISE = [
    "مرسی استاد دمت گرم",
    "سلام صبح بخیر",
    "❤️❤️❤️",
    "https://www.tradingview.com/x/jIM0DoiN/",
    "🤵‍♂️ به فیوچرزت واریز کن و از اوربیت بونوس بگیر!\nواریز ۳۰ دلار ⬅️ ۲۰ دلار بونوس\n"
    "واریز ۱۰۰ دلار ⬅️ ۵۰ دلار بونوس\nhttps://www.ourbit.com/activity/kol?inviteCode=CRYPTOSHIN",
    "⭕️ یک خبر خوب دارم✅عضویت کانالVIPرایگان💰فقط برای امروز 50 دلار کردم🟢",
    "",
    "   \n  ",
]


class TestRecall:
    """Nothing here may be dropped. These are real signals."""

    @pytest.mark.parametrize("text", SIGNALS)
    def test_every_real_signal_reaches_the_model(self, text: str) -> None:
        assert looks_like_signal(text).passed

    def test_a_signal_posted_alongside_a_referral_link_survives(self) -> None:
        """Promo detection must not swallow a signal that shares the message.

        The advertising rule fires only when the message carries no trading
        vocabulary *and* no direction, precisely so this case passes.
        """
        text = (
            "BTC\nلانگ\nمارکت\nاستاپ\n50000\nتیپی\n80000\n\n"
            "ثبت نام در اوربیت با کد رفرال ما: inviteCode=MAHANBIT3"
        )
        assert looks_like_signal(text).passed

    def test_management_instructions_are_not_chased(self) -> None:
        """Client decision, 2026-08-23: the channel does not manage our risk.

        ``ریسک فری کنین`` ("move the stop to entry") and "close half the
        position" are instructions about a trade that already exists. They are
        not acted on, so stage one has no reason to spend a call reaching for
        them. A rule was briefly added here to let numberless ones through and
        was removed again on that instruction.

        Some still pass -- ``Tp1 ✅ 49%`` carries a percentage -- and that is
        harmless: the model labels them and nothing downstream acts on it.
        """
        assert not looks_like_signal("Ace ریسک فری کنین").passed
        assert not looks_like_signal("نصف پوزیشن رو ببندین").passed

    def test_a_pre_signal_reaches_the_model(self) -> None:
        """Ticker and direction but no numbers yet.

        Not tradable -- there is no stop -- but the model should be the one to
        say so, because the same shape with a stop attached is a real signal.
        """
        verdict = looks_like_signal("LIT\n\n🟢long\n وارد شید تا نقاط بفرستم ...")
        assert verdict.passed
        assert verdict.reason == "direction and a ticker"


class TestNoise:
    @pytest.mark.parametrize("text", NOISE)
    def test_dropped(self, text: str) -> None:
        assert not looks_like_signal(text).passed

    def test_advertising_is_named_as_such(self) -> None:
        verdict = looks_like_signal("عضویت VIP رایگان! ثبت نام کنید، بونوس 50 دلار بگیرید")
        assert not verdict.passed
        assert verdict.reason == "advertising"

    def test_a_number_alone_is_not_enough(self) -> None:
        """Without trading vocabulary, a number is just a number."""
        assert not looks_like_signal("قیمت بیتکوین امروز 45000 شد").passed


class TestVerdict:
    def test_reports_what_it_saw(self) -> None:
        verdict = looks_like_signal("ACE\nشورت\nاستاپ\n0.30")
        assert verdict.has_price and verdict.has_direction and verdict.has_context

    def test_is_truthy(self) -> None:
        assert looks_like_signal("ACE\nشورت\nاستاپ\n0.30")
        assert not looks_like_signal("سلام")

    def test_does_not_extract_anything(self) -> None:
        """Stage one has no opinion about values -- that is the whole point.

        If this ever grows a ``prices`` field, the two-stage design has quietly
        become a one-stage one again.
        """
        verdict = looks_like_signal("ACE\nشورت\nاستاپ\n0.30")
        assert not hasattr(verdict, "prices")
        assert not hasattr(verdict, "symbol")
