"""Turning what a signal channel writes into what a venue understands.

Channels write ``BTC``, ``$BTC``, ``#BTCUSDT``, ``BTC/USDT``, ``BTCUSDT.P``,
``BTC-USDT PERP``, and the same again in Persian or Arabic digits with a
zero-width non-joiner in the middle. All of them mean one market.

The canonical form is ccxt's unified swap symbol, ``BASE/QUOTE:SETTLE``, e.g.
``BTC/USDT:USDT``. Choosing the library's own vocabulary rather than inventing
one means the adapters need no translation table of their own.
"""

from __future__ import annotations

import re
import unicodedata

#: Everything this project trades settles in USDT.
DEFAULT_QUOTE = "USDT"

#: Quote assets a channel might name explicitly, longest first so that
#: ``BTCUSDT`` is not mistaken for a ``USD``-quoted market with a stray T.
KNOWN_QUOTES = ("USDT", "USDC", "BUSD", "TUSD", "USD")

#: Decorations channels add for emphasis or formatting.
_STRIP_PREFIX = re.compile(r"^[\s$#@*_\-]+")
_STRIP_SUFFIX = re.compile(r"[\s.\-_]*(PERP(ETUAL)?|SWAP|FUTURES?|\.P|-P)\s*$", re.IGNORECASE)
#: Trailing decoration, for the channels that write ``**BTC**`` or ``BTC.``.
#: Safe because a ticker is alphanumeric, so nothing here can be part of one.
_STRIP_TRAILING = re.compile(r"[\s*#$@_\-.]+$")
_SEPARATORS = re.compile(r"[\s/\-_:]+")
#: Zero-width joiner and non-joiner, invisible and common in Persian text.
_ZERO_WIDTH = dict.fromkeys(map(ord, "​‌‍﻿"))

#: Names channels use that are not the ticker.
ALIASES = {
    "BITCOIN": "BTC",
    "XBT": "BTC",
    "ETHEREUM": "ETH",
    "ETHER": "ETH",
    "RIPPLE": "XRP",
    "SOLANA": "SOL",
    "DOGECOIN": "DOGE",
    "CARDANO": "ADA",
    "POLKADOT": "DOT",
    "AVALANCHE": "AVAX",
    "CHAINLINK": "LINK",
    "LITECOIN": "LTC",
    "POLYGON": "MATIC",
    "BINANCECOIN": "BNB",
    # Metals channels often write the common name beside the venue ticker.
    # BingX lists silver as XAG, and keeping SILVER would create the plausible
    # but nonexistent SILVER/USDT market.
    "SILVER": "XAG",
}


def normalize_digits(text: str) -> str:
    """Fold Persian and Arabic-Indic digits to ASCII.

    A symbol rarely contains digits, but tickers like ``1INCH`` do, and the same
    helper is wanted by the price parser -- a channel writing ``۴۵۰۰۰`` means
    45000.
    """
    return "".join(
        str(unicodedata.digit(ch)) if ch.isdigit() and not ch.isascii() else ch for ch in text
    )


def clean(raw: str) -> str:
    """Strip decoration and invisible characters, and upper-case."""
    text = unicodedata.normalize("NFKC", raw).translate(_ZERO_WIDTH)
    text = normalize_digits(text).strip().upper()
    text = _STRIP_PREFIX.sub("", text)
    text = _STRIP_SUFFIX.sub("", text)
    text = _STRIP_TRAILING.sub("", text)
    return text.strip()


def split_pair(text: str) -> tuple[str, str] | None:
    """Split a cleaned symbol into ``(base, quote)``.

    Returns ``None`` when there is nothing recognisable, so the caller can decide
    whether an unparsed symbol is a rejection or a prompt.
    """
    if not text:
        return None

    # An explicit separator settles it: BTC/USDT, BTC-USDT, BTC_USDT.
    parts = [p for p in _SEPARATORS.split(text) if p]
    if len(parts) >= 2 and parts[1] in KNOWN_QUOTES:
        return ALIASES.get(parts[0], parts[0]), parts[1]

    joined = "".join(parts)
    if not joined:
        return None

    # Glued form: peel a known quote off the end, longest first.
    for quote in KNOWN_QUOTES:
        if joined.endswith(quote) and len(joined) > len(quote):
            base = joined[: -len(quote)]
            return ALIASES.get(base, base), quote

    # Bare ticker: the quote is implied.
    return ALIASES.get(joined, joined), DEFAULT_QUOTE


def to_canonical(raw: str, *, settle: str = DEFAULT_QUOTE) -> str | None:
    """``'#btc-usdt perp'`` -> ``'BTC/USDT:USDT'``. ``None`` if unrecognisable."""
    pair = split_pair(clean(raw))
    if pair is None:
        return None
    base, quote = pair
    if not base or not base.isalnum():
        return None
    return f"{base}/{quote}:{settle}"


def base_of(canonical: str) -> str:
    return canonical.split("/", 1)[0]


def quote_of(canonical: str) -> str:
    return canonical.split("/", 1)[1].split(":", 1)[0]
