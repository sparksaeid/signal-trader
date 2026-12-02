"""Fields that have to move together, so an edit cannot violate a CHECK.

``risk_profile`` carries invariants the database enforces and the API did not:

* ``max_leverage >= leverage``
* ``array_length(entry_allocation, 1) = max_entries``

Both are reachable from the Mini App's gates sheet, and both surfaced the same
way -- as an ``IntegrityError`` escaping the request as a 500. The seeded profile
runs at leverage 3, so an owner dragging the leverage *ceiling* down to 2 (the
stepper's floor is 1) was one tap from a server error, on the screen whose whole
job is to make the rules feel safe to touch.

**The invariant is repaired, not reported.** A 422 saying "lower your leverage
before you lower its ceiling" describes a step the owner would have to take with
no way to take it -- ``leverage`` is not on the sheet. Lowering a ceiling below
the current setting has exactly one sensible reading, so the setting comes down
with it.

Pure functions over plain values: no ORM, no session, no I/O. The router applies
what these return.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from typing import Any

#: Six decimal places, matching ``Pct`` (``Numeric(9, 6)``). Anything finer is
#: rounded by the column, and a split whose parts no longer sum to 100 after
#: that rounding is a CHECK violation on write.
_PLACES = Decimal("0.000001")
_HUNDRED = Decimal(100)


def entry_split(count: int) -> list[Decimal]:
    """A front-weighted allocation across ``count`` entries, summing to 100.

    Front-weighted because a ladder is built into a move that may not come back:
    the first entry is the one that is certain to fill, so it carries the most
    size. The weights are ``count, count-1, ... 1`` normalised -- which gives the
    40/30/20/10 that a hand-written four-step ladder would have used anyway, and
    keeps its shape at every other length.

    The final share is the *remainder* rather than a seventh division, so the sum
    is exactly 100 at the column's precision rather than 99.999999.
    """
    if count < 1:
        raise ValueError(f"an allocation needs at least one entry, got {count}")

    weights = [Decimal(count - index) for index in range(count)]
    total = sum(weights, Decimal(0))

    shares = [(weight / total * _HUNDRED).quantize(_PLACES) for weight in weights[:-1]]
    shares.append(_HUNDRED - sum(shares, Decimal(0)))
    return shares


def companion_changes(current: Mapping[str, Any], changes: Mapping[str, Any]) -> dict[str, Any]:
    """What else has to change, given ``changes`` against ``current``.

    ``current`` is the profile as it stands; ``changes`` is the patch about to be
    applied. The result is the *additional* fields to set, and it is empty
    whenever the patch is already consistent -- which is the ordinary case, so
    this adds nothing to the audit record of a normal edit.
    """
    extra: dict[str, Any] = {}

    def after(field: str) -> Any:
        """The value ``field`` will hold once the patch lands."""
        return changes[field] if field in changes else current.get(field)

    # A ceiling below the setting it caps. The setting comes down to meet it.
    ceiling, leverage = after("max_leverage"), after("leverage")
    if ceiling is not None and leverage is not None and int(leverage) > int(ceiling):
        extra["leverage"] = int(ceiling)

    # A risk per trade above the ceiling on a trade's risk, in percent mode.
    # Every signal is then refused before it is sized -- the client's channels
    # at 11% and 5% under a 3% ceiling that was not on the screen (2026-09-14).
    # The setting that moved is the owner's intent, so the other follows it:
    # raising the risk raises the ceiling, lowering the ceiling lowers the risk.
    mode = after("risk_mode")
    if getattr(mode, "value", mode) in (None, "percent_balance"):
        value, ceiling_pct = after("risk_value"), after("max_risk_pct")
        if value is not None and ceiling_pct is not None:
            value, ceiling_pct = Decimal(str(value)), Decimal(str(ceiling_pct))
            if value > ceiling_pct:
                if "max_risk_pct" in changes and "risk_value" not in changes:
                    extra["risk_value"] = ceiling_pct
                else:
                    extra["max_risk_pct"] = value

    # An allocation whose length no longer matches the number of entries. Note
    # this reads `changes` for max_entries only -- an allocation that was already
    # inconsistent in the database is not this edit's to silently rewrite.
    if "max_entries" in changes:
        entries = int(changes["max_entries"])
        allocation = current.get("entry_allocation") or ()
        if len(allocation) != entries:
            extra["entry_allocation"] = entry_split(entries)

    # The take-profit pair, the other way round. Here the *array* is what the
    # screen edits -- a rung added, a slider moved -- and the count is a fact
    # about it, so the count follows rather than leading. Sending both would let
    # a client state a length its own array contradicts, and
    # `array_length(tp_shares, 1) = tp_count` is a CHECK, so that disagreement
    # would arrive as a 500.
    if "tp_shares" in changes:
        extra["tp_count"] = len(changes["tp_shares"])

    return extra


__all__ = ["companion_changes", "entry_split"]
