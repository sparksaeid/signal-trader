"""Text normalisation -- the step every parser runs before it looks at anything.

Persian signal channels break naive parsers in ways that have nothing to do with
trading, and all of them were observed in the real corpus this was written
against:

* **Persian and Arabic-Indic digits.** ``۵٪ سود`` and ``١,٠٠٠ دلار`` are digits
  to a reader and are not ``[0-9]`` to a regex. Unicode NFKC does *not* fold
  them -- it folds fullwidth ``１２３`` and leaves ``۱۲۳`` exactly as it found
  it -- so this has to be done by hand or a price written in Persian numerals is
  invisible.
* **Two ways to spell the same letter.** Arabic ``ي``/``ك`` versus Persian
  ``ی``/``ک`` are different code points that render near-identically. A channel
  that types on an Arabic keyboard writes ``تيپي`` where another writes
  ``تیپی``.
* **ZWNJ.** ``می‌شود``, ``تی‌پی``, ``سعید‌فیضیان`` -- an invisible U+200C sits
  inside words. Mapped to a space here, and the keyword patterns allow optional
  whitespace, so both spellings match one pattern.
* **Emoji as punctuation.** ``🎯تارگت:``, ``❌استاپ``, ``📉رمزارز RIVER``. The
  marker is glued to the keyword with no separator, so the emoji must become a
  space rather than simply vanish.

**Newlines are preserved, and that is the whole point.** The largest channel in
the corpus writes a label on one line and its value on the next::

    استاپ
    0.30
    تیپی
    0.20

Flattening that to a single line -- which is what "normalise whitespace"
usually means -- destroys the only thing that says which number is the stop.
Blank lines *are* dropped, so "the value is on the next line" stays true even
when the channel leaves a gap.

Nothing here is lossy in a way that matters, because the raw text is stored
verbatim on ``raw_message.text_body``; this output is only ever what patterns
are matched against.
"""

from __future__ import annotations

import re
import unicodedata

#: U+06F0..U+06F9 (Persian) and U+0660..U+0669 (Arabic-Indic) onto ASCII.
_DIGIT_MAP: dict[str, str | int | None] = {
    **{chr(0x06F0 + n): str(n) for n in range(10)},
    **{chr(0x0660 + n): str(n) for n in range(10)},
}

#: Letters that are the "same" letter typed on a different keyboard layout.
_LETTER_MAP = {
    "ي": "ی",  # ARABIC YEH -> FARSI YEH
    "ﻱ": "ی",
    "ﻲ": "ی",
    "ك": "ک",  # ARABIC KAF -> KEHEH
    "ﻙ": "ک",
    "ﻚ": "ک",
    "ة": "ه",
    "ۀ": "ه",
    "أ": "ا",
    "إ": "ا",
    "ٱ": "ا",
    "ؤ": "و",
    "ئ": "ی",
}

#: Punctuation that means the same thing as an ASCII character we can parse.
_PUNCT_MAP = {
    "٫": ".",  # ARABIC DECIMAL SEPARATOR
    "٬": ",",  # ARABIC THOUSANDS SEPARATOR
    "٪": "%",  # ARABIC PERCENT SIGN
    "،": ",",  # ARABIC COMMA
    "؛": ";",
    "؟": "?",
    "−": "-",  # MINUS SIGN
    "–": "-",  # EN DASH
    "—": "-",  # EM DASH
    "‐": "-",
    "‑": "-",
    "―": "-",
    "：": ":",
    "﴾": "(",
    "﴿": ")",
}

#: Zero-width and directional marks. Telegram inserts RTL/LTR marks around
#: numbers in mixed-direction text, which lands them *inside* what looks like a
#: price. Removed outright; ZWNJ is handled separately because it separates
#: words rather than decorating them.
_INVISIBLE = dict.fromkeys(
    [
        "​",  # ZERO WIDTH SPACE
        "‍",  # ZERO WIDTH JOINER (emoji sequences)
        "‎",  # LEFT-TO-RIGHT MARK
        "‏",  # RIGHT-TO-LEFT MARK
        "‪",  # LRE
        "‫",  # RLE
        "‬",  # PDF
        "‭",  # LRO
        "‮",  # RLO
        "⁦",  # LRI
        "⁧",  # RLI
        "⁨",  # FSI
        "⁩",  # PDI
        "﻿",  # BOM / ZWNBSP
        "︎",  # VARIATION SELECTOR-15
        "️",  # VARIATION SELECTOR-16
    ],
    "",
)

#: U+200C ZERO WIDTH NON-JOINER -> a space, not nothing. See module docstring.
_ZWNJ = "‌"

#: Arabic combining marks (harakat). Rare in signals, fatal when present:
#: ``اسـتاپ`` with a tatweel does not equal ``استاپ``.
_COMBINING = re.compile(r"[ً-ٰٟـ]")

_DIGIT_TABLE = str.maketrans(_DIGIT_MAP)
_TRANSLATION = str.maketrans({**_DIGIT_MAP, **_LETTER_MAP, **_PUNCT_MAP, **_INVISIBLE})

#: Horizontal whitespace only -- ``\n`` is deliberately excluded.
_HSPACE = re.compile(r"[^\S\n]+")
_BLANK_LINES = re.compile(r"\n\s*\n+")


def _is_symbolic(char: str) -> bool:
    """True for emoji and other pictographs, false for maths and currency.

    ``So`` covers ✅ ❌ 🎯 📉 and every other emoji in the corpus. ``Sm``
    (``≥``, ``+``) and ``Sc`` (``$``) are kept: a channel writes ``+43.28 %``
    and ``حجم ≥ ۵۰,۰۰۰$``, and both signs carry meaning.
    """
    return unicodedata.category(char) in {"So", "Sk"}


def strip_emoji(text: str) -> str:
    """Replace emoji with a space.

    A space, not the empty string: channels write ``🎯تارگت:`` and
    ``📉رمزارز RIVER`` with the marker glued to the word. Deleting the emoji
    would leave ``تارگت`` intact here but would silently weld neighbours
    together elsewhere, and a welded token matches nothing.
    """
    return "".join(" " if _is_symbolic(char) else char for char in text)


def fold_digits(text: str) -> str:
    """Persian and Arabic-Indic digits to ASCII, and nothing else."""
    return text.translate(_DIGIT_TABLE)


#: A number written with no digit before the decimal point: ``Entry : .09478``.
#: Read aloud it is 0.09478; read by a model that is also weighing "maybe the
#: channel dropped a zero elsewhere", it came back as *both* readings -- and
#: whichever landed first anchored the entry pruning, so the wrong one survived
#: (signal 3016, 2026-09-29, parsed at a tenth of its price). Channels write
#: leading-dot prices often enough that the fix belongs in the text, before any
#: reader -- model or regex -- forms a second opinion.
_LEADING_DOT = re.compile(r"(?<![\d.])\.(\d)")


def fix_leading_dot(text: str) -> str:
    """Give a decimal with no leading digit its zero: ``.09478`` -> ``0.09478``.

    The lookbehind leaves ``1.5`` and ``0.09478`` alone, and a dot that follows
    another dot (a sentence ending before a number on the next line) is left
    alone too. Idempotent, like :func:`normalize`.
    """
    return _LEADING_DOT.sub(r"0.\1", text)


def normalize(text: str) -> str:
    """Fold a raw Telegram message into the form the patterns are written for.

    Idempotent: ``normalize(normalize(t)) == normalize(t)``, which matters
    because the same text passes through here on ingestion and again on a
    re-parse.
    """
    if not text:
        return ""

    # NFKC first: it folds fullwidth and presentation forms into the shapes the
    # maps below expect, so ``ﻱ`` reaches _LETTER_MAP as a plain ``ي``.
    text = unicodedata.normalize("NFKC", text)
    text = _COMBINING.sub("", text)
    text = text.replace(_ZWNJ, " ")
    text = text.translate(_TRANSLATION)
    text = strip_emoji(text)

    # Line structure survives; horizontal runs collapse; blank lines go away so
    # that "the value is on the next line" holds even across a gap.
    text = _HSPACE.sub(" ", text)
    text = _BLANK_LINES.sub("\n", text)
    return "\n".join(line.strip() for line in text.split("\n")).strip()


def normalized_lines(text: str) -> list[str]:
    """:func:`normalize` split into non-empty lines, ready for a line scanner."""
    return [line for line in normalize(text).split("\n") if line]


__all__ = ["fold_digits", "normalize", "normalized_lines", "strip_emoji"]
