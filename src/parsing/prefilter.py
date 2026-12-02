"""Stage one: decide cheaply whether a message is worth a model call.

Deliberately shallow. It does **not** extract prices, and it does **not** decide
whether something is a signal -- that is the model's job in stage two. All it
does is drop the traffic that obviously is not: chat, advertising, screenshots,
"good morning everyone".

The rule is the reference project's, which is the right shape::

    has_price AND (has_direction OR has_context)

What is wrong with the reference is not the rule but its vocabulary. It looks
for ``\\b(buy|sell)\\b`` and ``XAUUSD`` because it was written for a forex desk
posting in English. Against these channels it matches **nothing**: ``شورت`` is
not ``sell``, tickers are bare (``ACE``, not ``ACEUSD``), and prices are written
in Persian digits. Ported unchanged it would reject 100% of the traffic while
reporting a clean zero-error rate.

**Messages managing an existing position are not chased.** ``ریسک فری کنین``
("move the stop to entry"), ``نصف پوزیشن رو ببندین`` ("close half") and
``فول تارگت`` are instructions, and the system deliberately does not act on
them: the client's decision of 2026-08-23 is that risk management belongs to the
owner and to this bot, not to the channel. A rule was briefly added here so that
numberless management messages would still reach the model; it was removed
again on that instruction. Some still pass -- ``Tp1 ✅ 49%`` carries a
percentage -- and that is fine: the model labels them, and nothing downstream
acts on the label. Do not re-add a rule that helps them through.

**Recall over precision, on purpose.** The two mistakes are not symmetric: a
message wrongly passed costs a fraction of a cent and some latency, and the
model then says "not a signal". A message wrongly dropped is a trade that never
happens, and nothing downstream will ever know it existed. So when the evidence
is ambiguous this passes, and the thresholds below are set to let noise through
rather than risk a signal.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from src.parsing import lexicon as lex
from src.parsing.normalize import normalize
from src.parsing.numbers import tokenize

#: Below this, there is nothing to read. The shortest real signal-ish message in
#: the corpus is ``Tp1✅`` at four characters once emoji are stripped.
MIN_LENGTH = 3

#: A bare ticker: 2-14 Latin characters, optionally leading digits (``1000RATS``).
_TICKER = re.compile(r"(?<![A-Za-z0-9])(?:\d{1,4})?[A-Za-z]{2,12}(?![A-Za-z0-9])")

#: Words that make a message *about trading* even with no direction word:
#: stop, target, entry, leverage, and the management vocabulary.
_CONTEXT = (
    lex.STOP_TERM,
    lex.TP_TERM,
    lex.ENTRY_TERM,
    lex.LEVERAGE_TERM,
    lex.BREAKEVEN_TERM,
    lex.TP_HIT_TERM,
    lex.SL_HIT_TERM,
    lex.CLOSE_TERM,
    lex.CANCEL_TERM,
)


@dataclass(frozen=True, slots=True)
class Verdict:
    """Whether to spend a model call, and what the decision rested on."""

    passed: bool
    reason: str
    has_price: bool = False
    has_direction: bool = False
    has_context: bool = False

    def __bool__(self) -> bool:
        return self.passed


def _has_price_like(text: str) -> bool:
    """Any number that survives the role rules, or any percentage.

    Uses the same tokeniser as validation so the two agree about what a number
    is -- ``15min``, ``اهرم 75`` and ``13 درصد`` are not prices anywhere in this
    codebase. Percentages count here even though they are not prices, because
    ``Tp1 ✅ 49%سووود`` is a management message worth reading.
    """
    tokens = tokenize(text)
    return any(t.is_price_candidate for t in tokens) or any(t.role == "percent" for t in tokens)


def looks_like_signal(raw: str) -> Verdict:
    """Stage one. Cheap, permissive, and never the final word."""
    if not raw or not raw.strip():
        return Verdict(False, "empty")

    text = normalize(lex.strip_urls(raw))
    if len(text) < MIN_LENGTH:
        return Verdict(False, "too short to carry a signal")

    has_price = _has_price_like(text)
    has_direction = bool(lex.LONG_TERM.search(text) or lex.SHORT_TERM.search(text))
    has_context = any(pattern.search(text) for pattern in _CONTEXT)

    # Advertising is the largest single category in these channels -- roughly one
    # message in six -- and it is dense with numbers: deposit tiers, bonus
    # amounts, volume thresholds, even worked examples using leverage. It is
    # dropped only when it carries none of the trading vocabulary a real signal
    # or a real management note would, which keeps a signal posted alongside a
    # referral link from being thrown away with it.
    if lex.PROMO_TERM.search(text) and not (has_context and has_direction):
        return Verdict(False, "advertising", has_price, has_direction, has_context)

    if has_price and (has_direction or has_context):
        return Verdict(True, "price with direction or context", has_price, has_direction, True)

    # A message naming a coin and a direction but no number yet: the "enter now,
    # I'll send the points" archetype. Not tradable on its own -- there is no
    # stop -- but the model should be the one to say so, because the same shape
    # with a stop attached is a perfectly good signal.
    if has_direction and _TICKER.search(text):
        return Verdict(True, "direction and a ticker", has_price, True, has_context)

    return Verdict(False, "no trading vocabulary", has_price, has_direction, has_context)


__all__ = ["MIN_LENGTH", "Verdict", "looks_like_signal"]
