"""Finding numbers in a message, and knowing which ones are prices.

Extracting numbers is easy. Knowing which of them is a *price* is the entire
problem, and it is where the reference project's parser was weakest: its
prefilter matched ``\\b\\d{1,5}(?:\\.\\d{1,5})?\\b``, which happily accepts the
``15`` in ``15min``, the ``75`` in ``اهرم 75``, the ``13`` in
``13 درصد از سرمایه``, and the ``2`` in ``RR2``. Any of those reaching a price
field is not a failed parse -- it is a *confident wrong answer*, which is the
only kind that costs money.

So a number carries the context it was found in. Two things disqualify it:

* **A glued unit** -- letters touching the digits: ``15min``, ``RR2``,
  ``1000RATS``, ``Leverage10X``. A price is never written that way.
* **A claiming role word** -- ``اهرم``/leverage, ``درصد``/``%``, a timeframe.

**Roles attach directionally, and tightly.** That is not a stylistic choice; a
window-based rule ("any role word within N characters") is actively dangerous
here. The corpus contains the stop line ``Sl 90.24(1%)`` -- a real stop price
with the risk written next to it as a percentage. Under a symmetric window the
``%`` claims ``90.24``, the stop is discarded as "not a price", and the signal
opens a leveraged position **with no stop attached**. That is the single worst
outcome this system can produce, and it arrives silently.

So: a percent sign claims the number *immediately before* it, allowing only
whitespace between. A leverage word claims the number *immediately after* it.
Nothing claims a number across a bracket.

Decimals only. ``float`` never appears in this module: ``0.0010700`` is a real
stop price from the corpus, and binary floating point is not a format for money.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

#: A bare number: digits, optional thousands groups, optional fraction.
#:
#: **No sign.** A price is never negative, and consuming a leading ``-`` breaks
#: the most common way this corpus writes a target list::
#:
#:     تارگت:
#:     2.3263-2.1221
#:
#: With a sign in the pattern that reads as ``2.3263`` and ``-2.1221``, the
#: second is dropped for being negative, and the signal quietly places one
#: take-profit where the channel asked for two. Without it, the hyphen is what
#: it looks like -- a separator -- and both targets survive.
#:
#: Signed results like ``+43.28 %`` still parse, as unsigned magnitudes claimed
#: by the ``percent`` role, which is all they were ever allowed to be.
_NUMBER = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")

#: Latin or Arabic-script letter. Used for the glued-unit test.
_LETTER = re.compile(r"[A-Za-z؀-ۿ]")

# --- Directional role tests. Each looks only where that role can legally sit.

#: ``13 درصد``, ``+43.28 %``, ``(1%)`` -- the sign follows its number.
#:
#: The second branch catches the *low end of a range*: ``10 تا 14 درصد سرمایه``
#: ("10 to 14 percent of capital"). Only the ``14`` touches the word, so
#: without this the ``10`` survives as a price candidate -- and in a
#: label-and-value channel a stray ``10`` on the wrong line becomes an entry.
#:
#: ``الی`` is a second Persian word for "to", and leaving it out was not
#: harmless. The corpus line ``6 الی 3 درصد سرمایه`` fed ``6`` through as an
#: entry price on an ETH short whose real stop was 2700 -- the geometry check
#: then rejected a perfectly good signal for having a target "above" its
#: entry. A missing synonym became a lost trade.
_PERCENT_AFTER = re.compile(
    r"^\s*(?:%|درصد|percent)|^\s*(?:تا|الی|to)\s*[\d,.]+\s*(?:%|درصد|percent)", re.IGNORECASE
)

#: ``اهرم 25``, ``لوریج 3``, ``Leverage : 15X``, ``Leverage10X`` -- the word
#: precedes its number, optionally with a colon or an ``x``.
_LEVERAGE_BEFORE = re.compile(r"(?:اهرم|لور[یج]ج?|lev(?:erage)?)\s*[:x×]?\s*$", re.IGNORECASE)

#: ``25x``, ``10×``, ``15X`` -- the multiplier follows. ``×`` is U+00D7, which
#: one channel uses in place of the letter, and which no ``[xX]`` class catches.
_LEVERAGE_AFTER = re.compile(r"^\s*[xX×](?!\w)")

#: ``تایم فریم 15``, ``Time Frame : 15min``.
_TIMEFRAME_BEFORE = re.compile(r"(?:تایم\s*فریم|تایم|time\s*frame|tf)\s*[:]?\s*$", re.IGNORECASE)

#: ``RR2``, ``RR 2``.
_RR_BEFORE = re.compile(r"(?<!\w)(?:rr|ریوارد)\s*$", re.IGNORECASE)

#: A unit glued to the digits that proves a timeframe: ``15min``, ``4h``.
_TIMEFRAME_UNIT = re.compile(r"^(?:m|min|mins|minute|h|hr|hour|d|day|w|week)(?!\w)", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class NumberToken:
    """One number found in text, with enough context to judge it."""

    value: Decimal
    text: str
    start: int
    end: int
    #: ``None`` when nothing claimed it -- i.e. it may be a price.
    role: str | None = None
    #: A unit written against the digits, e.g. ``min`` in ``15min``.
    glued: str | None = None

    @property
    def is_price_candidate(self) -> bool:
        """True only when nothing has disqualified it: unclaimed and positive."""
        return self.role is None and self.glued is None and self.value > 0

    @property
    def decimals(self) -> int:
        exponent = self.value.as_tuple().exponent
        return -exponent if isinstance(exponent, int) and exponent < 0 else 0


def _to_decimal(raw: str) -> Decimal | None:
    try:
        return Decimal(raw.replace(",", ""))
    except InvalidOperation:
        return None


def _glued_unit(text: str, start: int, end: int) -> str | None:
    """The letters touching this number, if any.

    Checked on both sides: ``15min`` is disqualified by what follows,
    ``1000RATS`` and ``RR2`` by the same rule, and ``Leverage10X`` by what
    precedes. A ticker beginning with digits is the reason the leading side
    matters -- ``1000RATS`` must not contribute a price of 1000.
    """
    after = text[end : end + 8]
    if after and _LETTER.match(after):
        return after
    before = text[max(0, start - 12) : start]
    if before and _LETTER.match(before[-1]):
        return before
    return None


def _role_of(text: str, start: int, end: int) -> str | None:
    """Which named role claims this number, looking only where it could sit."""
    before = text[max(0, start - 16) : start]
    # Wide enough to see ``تا 14 درصد`` -- the range branch of _PERCENT_AFTER
    # needs to read past a second number to reach the unit word. Every test
    # below is anchored at ``^``, so a longer slice does not loosen any of them.
    after = text[end : end + 24]

    if _PERCENT_AFTER.match(after):
        return "percent"
    if _LEVERAGE_BEFORE.search(before) or _LEVERAGE_AFTER.match(after):
        return "leverage"
    if _TIMEFRAME_BEFORE.search(before) or _TIMEFRAME_UNIT.match(after.lstrip()):
        return "timeframe"
    if _RR_BEFORE.search(before):
        return "rr"
    return None


def tokenize(text: str) -> list[NumberToken]:
    """Every number in ``text``, annotated with what claims it.

    ``text`` is expected to have been through :func:`src.parsing.normalize`, so
    Persian digits are already ASCII and emoji are already gone.
    """
    tokens: list[NumberToken] = []
    for match in _NUMBER.finditer(text):
        value = _to_decimal(match.group(0))
        if value is None:
            continue
        start, end = match.span()
        tokens.append(
            NumberToken(
                value=value,
                text=match.group(0),
                start=start,
                end=end,
                role=_role_of(text, start, end),
                glued=_glued_unit(text, start, end),
            )
        )
    return tokens


def prices_in(text: str) -> list[Decimal]:
    """Just the numbers that could be prices, in the order they were written."""
    return [t.value for t in tokenize(text) if t.is_price_candidate]


def looks_like_price_line(text: str) -> bool:
    """Whether a line is a bare price, or a short list of them.

    Used by the line scanner for the ``label on one line, value on the next``
    layout: after ``استاپ`` the next line is expected to be nothing but a
    number.
    """
    stripped = text.strip()
    if not stripped:
        return False
    if not prices_in(stripped):
        return False
    return not _LETTER.search(_NUMBER.sub("", stripped))


__all__ = [
    "NumberToken",
    "looks_like_price_line",
    "prices_in",
    "tokenize",
]
