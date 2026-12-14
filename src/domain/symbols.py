"""How a canonical signal symbol reads on a broker.

The parser canonicalises every instrument into ccxt's crypto vocabulary
(``XAU/USDT:USDT``). A broker card and a broker denial should read the
instrument the way the terminal lists it, not the exchange pair. This is a
display helper only; resolution against the terminal's actual symbol list lives
in :mod:`src.exchanges.mt5`.
"""

from __future__ import annotations

#: Canonical base -> the broker's usual display name. The terminal's exact list
#: still wins when a spec is available; this is the fallback for a trade that
#: was denied before it reached the venue, and for a card with no trade yet.
_BROKER_ALIASES: dict[str, str] = {
    "USOIL": "WTIUSD",
    "WTI": "WTIUSD",
    "UKOIL": "BRENTUSD",
    "BRENT": "BRENTUSD",
    "US30": "US30",
    "NAS100": "NAS100",
    "SPX500": "SPX500",
}


def broker_display(symbol: str) -> str:
    """The broker's spelling for a canonical signal symbol.

    ``XAU/USDT:USDT`` -> ``XAUUSD``; ``USOIL/USDT:USDT`` -> ``WTIUSD``;
    ``US30/USDT:USDT`` -> ``US30``. A symbol with no pair is already the
    broker's name and is returned unchanged.
    """
    pair = symbol.split(":", 1)[0]
    base, separator, quote = pair.partition("/")
    if not separator:
        return pair
    alias = _BROKER_ALIASES.get(base.upper())
    if alias:
        return alias
    return f"{base}{'USD' if quote.upper() == 'USDT' else quote}"


__all__ = ["broker_display"]
