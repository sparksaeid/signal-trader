"""``/reports`` -- realized results over a window.

Realized only, and the schema says so by having no field for anything else. An
open position's profit is a mark price: a number that needs a call to the venue
and changes while it is being read. Mixing it in would make a report that moves
when nothing happened.
"""

from __future__ import annotations

from src.api.schemas.base import Amount, ApiResponse, Timestamp


class EquityPoint(ApiResponse):
    """One step of the curve. Cumulative, so the chart is a running total."""

    at: Timestamp
    equity: Amount
    #: Which trade moved it. Lets a point on the chart open the trade behind it.
    trade_id: int


class ClosedOut(ApiResponse):
    """One finished trade, for the R distribution.

    An average is a summary of a shape. A screen that only ever showed the
    average could not tell "consistently just above 1R" from "one enormous
    winner and a row of small losses", which are different systems.
    """

    trade_id: int
    channel: str
    symbol: str
    #: ``null`` where nothing recorded a planned risk. Not zero: the row still
    #: counted towards net and the win rate, and a zero would put it in the
    #: middle of the histogram as if it had broken even.
    r: Amount | None = None
    net: Amount
    exit: str | None = None


class SliceOut(ApiResponse):
    """One row of a breakdown -- a channel, a symbol or an account."""

    key: str
    label: str
    trades: int = 0
    wins: int = 0
    win_rate: Amount
    realized_pnl: Amount
    fees: Amount


class SignalTallyOut(ApiResponse):
    """Resolved outcomes. ``signals = wins + losses + rejected``; open is separate."""

    signals: int = 0
    wins: int = 0
    losses: int = 0
    rejected: int = 0
    open: int = 0


class DayOut(ApiResponse):
    """One local day of the window: its net result after fees."""

    day: str
    net: Amount
    trades: int = 0
    wins: int = 0


class BalancePointOut(ApiResponse):
    at: Timestamp
    total: Amount


class ReportOut(ApiResponse):
    """A window of trading."""

    since: Timestamp
    until: Timestamp

    trades: int = 0
    wins: int = 0
    losses: int = 0
    win_rate: Amount
    realized_pnl: Amount
    fees: Amount
    #: After fees. The number that is actually in the account.
    net: Amount

    #: Average R over the trades that recorded a planned risk. ``null`` rather
    #: than zero when none did: "no data" and "broke even" are different things
    #: and a zero would be read as the second.
    avg_r: Amount | None = None
    best: Amount
    worst: Amount
    #: Deepest peak-to-trough on the running total -- what holding the account
    #: felt like, which is not the same as the largest single loss.
    max_drawdown: Amount

    equity: tuple[EquityPoint, ...] = ()
    closed: tuple[ClosedOut, ...] = ()
    by_channel: tuple[SliceOut, ...] = ()
    by_symbol: tuple[SliceOut, ...] = ()
    by_account: tuple[SliceOut, ...] = ()

    #: The dashboard's three: the signal tally, the days, the balance line.
    signals: SignalTallyOut = SignalTallyOut()
    daily: tuple[DayOut, ...] = ()
    balance: tuple[BalancePointOut, ...] = ()


__all__ = [
    "BalancePointOut",
    "ClosedOut",
    "DayOut",
    "EquityPoint",
    "ReportOut",
    "SignalTallyOut",
    "SliceOut",
]
