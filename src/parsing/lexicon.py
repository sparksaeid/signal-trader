"""The trading vocabulary these channels actually use, in Persian and English.

Every pattern here was written against the real corpus, not imagined. That
matters, because the reference project's prefilter was built for a forex desk
posting in English -- it looked for ``\\b(buy|sell)\\b`` and ``XAUUSD`` -- and
against a Persian crypto channel it matches nothing at all. ``شورت`` is not
``sell``, and a parser that only knows the second one rejects a hundred per cent
of the traffic while reporting a clean zero-error rate.

Patterns run against :func:`src.parsing.normalize.normalize` output, which means
they can assume: ASCII digits, Persian ``ی``/``ک`` rather than the Arabic
letters, no emoji, and ZWNJ already turned into a space. That last one is why
multi-word terms are written with ``\\s*`` between the parts -- ``تی‌پی``,
``تی پی`` and ``تیپی`` are one term written three ways, and after normalisation
the first two are identical.

Persian is not word-delimited the way ``\\b`` assumes, so the English terms are
anchored with explicit ``(?<!\\w)``/``(?!\\w)`` guards and the Persian ones rely
on being long enough not to occur inside another word.
"""

from __future__ import annotations

import re

from src.domain.enums import Side

#: Persian has no case; the flag is for the English half.
_FLAGS = re.IGNORECASE | re.MULTILINE

# ---------------------------------------------------------------------------
# Direction
# ---------------------------------------------------------------------------

#: ``خرید``/``فروش`` ("buy"/"sell") are included but are the weakest evidence in
#: the set: they are ordinary words that appear in advertising copy. The
#: classifier requires corroborating structure before trusting them.
LONG_TERM = re.compile(r"لانگ|بای|(?<!\w)long(?!\w)|(?<!\w)buy(?!\w)|خرید", _FLAGS)
SHORT_TERM = re.compile(r"شورت|(?<!\w)short(?!\w)|(?<!\w)sell(?!\w)|فروش", _FLAGS)

#: Strong forms only -- no ordinary-word overlap. Used where the weak terms
#: would be too eager, e.g. deciding whether a promo message is a signal.
LONG_STRICT = re.compile(r"لانگ|(?<!\w)long(?!\w)", _FLAGS)
SHORT_STRICT = re.compile(r"شورت|(?<!\w)short(?!\w)", _FLAGS)

SIDE_TERMS: dict[Side, re.Pattern[str]] = {Side.LONG: LONG_TERM, Side.SHORT: SHORT_TERM}
SIDE_STRICT: dict[Side, re.Pattern[str]] = {Side.LONG: LONG_STRICT, Side.SHORT: SHORT_STRICT}

# ---------------------------------------------------------------------------
# Price roles
# ---------------------------------------------------------------------------

#: ``اس ال`` is "S L" spelled phonetically in Persian letters.
#: ``اسناپ`` is a real typo for ``استاپ`` in the corpus -- ن for ت, adjacent
#: keys. It is included because the cost of missing it is a signal parsed with
#: no stop, which this parser then refuses outright.
STOP_TERM = re.compile(
    r"استاپ|اسناپ|حد\s*ضرر|اس\s*ال|(?<!\w)sl(?!\w)|stop\s*-?\s*loss|(?<!\w)stop(?!\w)",
    _FLAGS,
)

#: ``تیپی`` is "TP" spelled phonetically; ``تارگت`` is "target" borrowed whole.
#: The label swallows its own index: ``Tp1``, ``Tp 2``, ``Tp:1``. That digit
#: is an ordinal, not a price, and the extractor discards any number lying
#: inside a label span. ``(?![\d.])`` is what stops the label eating a real
#: price -- without it ``Tp 0.60`` matches "Tp 0" and the target becomes 60.
TP_TERM = re.compile(
    r"تی\s*پی|تارگت|هدف|target|take\s*-?\s*profit"
    r"|(?<!\w)tps?(?:\s*[:.]?\s*\d(?![\d.]))?(?!\w)",
    _FLAGS,
)

#: ``نقطه`` means "point", and is how one channel introduces the entry price:
#: ``در نقطه 2.5305 پوزیشن شورت باز کنید``.
#: ``Entry1``, ``Entry 2``, ``ENTRY 1:`` -- same index rule as TP_TERM. The
#: previous form ended in ``(?!\w)``, which meant ``Entry1`` matched nothing
#: at all: the guard saw the digit as a word character and refused. Both
#: entry prices of every laddered signal in one channel were landing in the
#: unlabelled bucket because of it.
ENTRY_TERM = re.compile(
    r"نقطه\s*ورود|نقطه|ورود|انتری"
    r"|(?<!\w)entr(?:y|ies)(?:\s*[:.]?\s*\d(?![\d.]))?(?!\w)",
    _FLAGS,
)

# ---------------------------------------------------------------------------
# Execution parameters
# ---------------------------------------------------------------------------

LEVERAGE_TERM = re.compile(r"اهرم|لور[یج]ج?|(?<!\w)(?:lev(?:erage)?|lv)(?!\w)", _FLAGS)

#: Captures the number in both orders: ``اهرم 25`` and ``25x``.
#:
#: Two details are corpus-driven rather than tidy. The separator class allows
#: ``.`` and ``,`` because the channel writes ``اهرم. ۵۰`` and ``اهرم ,50`` --
#: punctuation between the label and its value, which reads as a decimal point
#: if the pattern only expects whitespace. And the multiplier class includes
#: ``×`` (U+00D7), which one channel uses in place of the letter x; no
#: ``[xX]`` class catches it, and the number then survives as a price.
#:
#: The VIP feed writes ``LV : MAX (14) X`` and ``LV : MAX (10_12) X``.  Keep
#: this on one physical line: a leverage label with no value must never reach
#: across a newline and claim the next entry or target.  For a range such as
#: ``اهرم 5×10`` the first (safer) value is captured; the risk profile still
#: applies its own ceiling afterwards.
LEVERAGE_VALUE = re.compile(
    r"(?:اهرم|لور[یج]ج?|(?<!\w)(?:lev(?:erage)?|lv)(?!\w))"
    r"[^\S\r\n]*[:=.,]?[^\S\r\n]*(?:max(?:imum)?[^\S\r\n]*)?"
    r"[([]?[^\S\r\n]*(\d{1,3})"
    r"|(?<!\w)(\d{1,3})\s*[xX×](?!\w)",
    _FLAGS,
)

MARKET_TERM = re.compile(r"مارکت|بازار|(?<!\w)market(?!\w)", _FLAGS)
LIMIT_TERM = re.compile(r"لیمیت|(?<!\w)limit(?!\w)", _FLAGS)

CROSS_TERM = re.compile(r"کراس|(?<!\w)cross(?!\w)", _FLAGS)
ISOLATED_TERM = re.compile(r"ایزوله|ایزوله ت|(?<!\w)isolated(?!\w)", _FLAGS)

#: ``13 درصد از سرمایه`` / ``10 تا 14 درصد سرمایه`` -- the channel's own sizing
#: suggestion. Captured so that it can be *recorded and then ignored*: position
#: size is the risk engine's decision, and a channel recommending 14% of capital
#: at 75x leverage is precisely the advice this system exists not to take.
CAPITAL_PCT = re.compile(
    r"(\d{1,3})(?:\s*(?:تا|الی)\s*(\d{1,3}))?\s*درصد(?:\s*از)?\s*(?:سرمایه|ولت|حساب)", _FLAGS
)

#: ``رمزارز BTC`` -- "cryptocurrency X", how one channel introduces the coin.
COIN_PREFIX = re.compile(r"رمزارز|جفت\s*ارز|کوین|شاخص|(?<!\w)coin(?!\w)|(?<!\w)ارز(?!\w)", _FLAGS)

TIMEFRAME_TERM = re.compile(
    r"تایم\s*فریم|تایم|time\s*frame|(?<!\w)tf(?!\w)|(?<!\w)\d{1,3}\s*(?:m|min|h|d)(?!\w)",
    _FLAGS,
)

# ---------------------------------------------------------------------------
# Management -- messages about a position that already exists
# ---------------------------------------------------------------------------

#: Persian ordinals, for ``تارگت اول`` ("first target").
ORDINALS: dict[str, int] = {
    "اول": 1,
    "یک": 1,
    "دوم": 2,
    "دو": 2,
    "سوم": 3,
    "سه": 3,
    "چهارم": 4,
    "چهار": 4,
    "پنجم": 5,
    "پنج": 5,
}
_ORD = "|".join(ORDINALS)
ORDINAL_TERM = re.compile(_ORD, _FLAGS)

TP_HIT_TERM = re.compile(
    rf"تارگت\s*(?:{_ORD})|فول\s*تارگت|به\s*تارگت\s*رسید|هدف\s*(?:{_ORD})|"
    r"(?<!\w)tp\s*\d\s*(?:hit|done)(?!\w)",
    _FLAGS,
)
SL_HIT_TERM = re.compile(r"استاپ\s*(?:خورد|شد)|حد\s*ضرر\s*خورد|(?<!\w)sl\s*hit(?!\w)", _FLAGS)

#: ``ریسک فری کنین`` -- "make it risk-free" -- is the phrase this corpus
#: uses most, and it means the same thing: move the stop to the entry so the
#: trade can no longer lose. Ten-odd messages were being filed as "no
#: direction found" for want of it, which is the wrong shape of wrong -- a
#: breakeven instruction is an action, not a non-signal.
#:
#: ``استاپ این معامله رو بزارید نقطه ورود`` -- "put this trade's stop at the
#: entry point". A breakeven instruction, and the most common management message
#: in the corpus. Reading it as a new signal would open a position; reading it
#: as a plain stop update needs the entry price, which is on the *original*
#: message, not this one.
BREAKEVEN_TERM = re.compile(
    r"استاپ.{0,30}(?:نقطه\s*ورود|سر\s*به\s*سر|بریک\s*ایون)|"
    r"(?:نقطه\s*ورود|سر\s*به\s*سر).{0,30}استاپ|"
    r"ریسک\s*فری|"
    r"break\s*-?\s*even",
    _FLAGS,
)

#: Negation, checked *before* any hit-detector runs.
#:
#: ``هنوز تارگت اول هم نخورده`` means "TP1 has not even hit yet" and contains
#: the exact token a target-hit rule looks for. Persian negates with the
#: prefix ``نـ`` on the verb, so the negated and affirmative forms differ by a
#: single character: ``فعال شد`` (it filled) against ``فعال نشد`` (it never
#: filled). Acting on the wrong one closes a position that is still open, or
#: opens one the channel just cancelled.
NEGATION_TERM = re.compile(
    r"هنوز|نخورد|نشد|نرسید|نزد|نمی|باید.{0,20}می\s*شد|(?<!\w)not?\s+(?:yet|hit)(?!\w)",
    _FLAGS,
)

CLOSE_TERM = re.compile(r"ببندید|بستن|کلوز|خروج|(?<!\w)close(?!\w)|(?<!\w)exit(?!\w)", _FLAGS)
CANCEL_TERM = re.compile(r"کنسل|لغو|باطل|(?<!\w)cancel(?!\w)|(?<!\w)void(?!\w)", _FLAGS)

# ---------------------------------------------------------------------------
# Noise
# ---------------------------------------------------------------------------

#: Referral and bonus advertising -- roughly one message in six across the
#: corpus, and every one is full of numbers that look like prices:
#: ``واریز ۱,۰۰۰ دلار ⬅️ ۲۵۰ دلار بونوس``.
PROMO_TERM = re.compile(
    r"ثبت\s*نام|رفرال|refer(?:ral)?|invitecode|بونوس|bonus|جایزه|کمپین|"
    r"عضویت|(?<!\w)vip(?!\w)|کد\s*معرف|پراپ|واریز\s*کن|تخفیف|کارمزد",
    _FLAGS,
)

URL_TERM = re.compile(r"https?://\S+|t\.me/\S+|www\.\S+", _FLAGS)


def strip_urls(text: str) -> str:
    """Remove URLs before number extraction.

    ``https://www.tradingview.com/x/jIM0DoiN/`` and ``?inviteCode=MAHANBIT3``
    contain digits a price scanner would otherwise pick up, and in one of the
    channels a chart link sits directly above the signal text.
    """
    return URL_TERM.sub(" ", text)


__all__ = [
    "BREAKEVEN_TERM",
    "CANCEL_TERM",
    "CAPITAL_PCT",
    "CLOSE_TERM",
    "COIN_PREFIX",
    "CROSS_TERM",
    "ENTRY_TERM",
    "ISOLATED_TERM",
    "LEVERAGE_TERM",
    "LEVERAGE_VALUE",
    "LIMIT_TERM",
    "LONG_STRICT",
    "LONG_TERM",
    "MARKET_TERM",
    "NEGATION_TERM",
    "ORDINALS",
    "ORDINAL_TERM",
    "PROMO_TERM",
    "SHORT_STRICT",
    "SHORT_TERM",
    "SIDE_STRICT",
    "SIDE_TERMS",
    "SL_HIT_TERM",
    "STOP_TERM",
    "TIMEFRAME_TERM",
    "TP_HIT_TERM",
    "TP_TERM",
    "URL_TERM",
    "strip_urls",
]
