"""``/system`` -- what the whole machine is doing, and the two switches.

This is the first screen the Mini App paints and the one it returns to, so the
shape here is chosen to answer the dashboard's questions in a single request:
is trading allowed, what is each account doing today, what is open, and is
anything unprotected.

**It is a projection of :class:`~src.reporting.queries.StatusSnapshot`, not a
second query.** Phase 6 built that for ``/status`` in the bot and said so
explicitly: *"the same picture the Mini App's status endpoint wants, already
assembled as plain values with no network and no ORM rows -- it should be reused
rather than rewritten."* Two assemblers for one picture is how the bot and the
app start disagreeing about whether a position is protected.

**No unrealized P&L, deliberately.** It needs a mark price and a mark price is a
call to the venue; a REST handler that reaches out to BingX is a handler that
times out when BingX is slow, on the screen the owner opens when they are
worried. Live prices arrive over the WebSocket instead, where being late is
visible rather than fatal.
"""

from __future__ import annotations

from src.api.schemas.base import Amount, ApiRequest, ApiResponse, Timestamp
from src.domain.enums import Environment, HealthStatus, Side, TradeStatus


class AccountToday(ApiResponse):
    """One exchange account, and what it has done since the owner's midnight."""

    account_id: int
    label: str
    environment: Environment
    health: HealthStatus
    open_positions: int = 0
    trades_today: int = 0
    tp_today: int = 0
    sl_today: int = 0
    realized_pnl_today: Amount
    fees_today: Amount


class OpenPosition(ApiResponse):
    """One live position, as the owner would describe it.

    A summary, not the detail view: enough for a card in a list. ``GET
    /trades/{id}`` carries the order and fill timeline.
    """

    trade_id: int
    symbol: str
    side: Side
    status: TradeStatus
    qty: Amount
    avg_entry: Amount | None = None
    stop: Amount | None = None
    #: The stop has moved from where it started -- usually to break-even or
    #: better. Its own field because it is the difference between a position
    #: that can still lose the planned amount and one that cannot.
    trailed: bool = False
    #: The venue has acknowledged the stop. ``false`` here is the single most
    #: important bit on the screen.
    protected: bool = False
    targets_done: int = 0
    targets_total: int = 0
    #: Whose position it is, so a card can name the account.
    account_id: int | None = None
    #: What a return on margin is measured against.
    leverage: int = 1

    #: The venue's last pushed price, when it is recent enough to show as live.
    #: **Not fetched to answer this request.** The positions stream carries it
    #: and a cache holds the newest; a handler that called the venue for a price
    #: would fan out once per open symbol and time out whenever the venue is
    #: slow -- on the screen the owner opens because something is worrying them.
    #: ``null`` means nothing recent arrived, and the client shows realized only
    #: rather than a number from four minutes ago.
    mark: Amount | None = None
    #: Whether ``mark`` currently contains the last trade (preferred for chart
    #: comparison) or the venue mark used as a fallback.  The compatibility
    #: field keeps its old name; this field makes its meaning explicit.
    price_source: str | None = None
    unrealized_pnl: Amount | None = None


class SystemState(ApiResponse):
    """The dashboard, in one response."""

    generated_at: Timestamp
    #: The global answer, after the kill switch, the enabled flag and any soft
    #: pause. Per-account and per-signal gates are evaluated separately and are
    #: not folded in here.
    trading_allowed: bool
    kill_switch: bool = False
    kill_reason: str | None = None
    kill_by: str | None = None
    paused_until: Timestamp | None = None

    accounts: tuple[AccountToday, ...] = ()
    positions: tuple[OpenPosition, ...] = ()

    channels_trading: int = 0
    channels_monitoring: int = 0
    channels_total: int = 0

    #: Queued and not yet delivered. A number that is not zero and not falling
    #: means the owner is being told less than the system knows.
    pending_notifications: int = 0

    #: The owner's zone, so the client can render a timestamp locally without
    #: guessing from the device -- which is wrong for anyone travelling.
    timezone: str
    #: Reported, never enforced here. The client greys out the controls; the
    #: server refuses independently, because a disabled button is not a
    #: permission check.
    live_trading_enabled: bool = False


class KillSwitchRequest(ApiRequest):
    """Engage or release. Releasing needs no reason; engaging always has one."""

    engaged: bool
    reason: str | None = None


class PauseRequest(ApiRequest):
    """A soft stop with an expiry.

    Hours rather than an instant, because every caller of this is a button
    labelled "1 / 4 / 12 / 24 hours" and a client computing a deadline is a
    client that can compute it in the wrong timezone. ``0`` lifts the pause.
    """

    hours: int


class ArmRequest(ApiRequest):
    """Arm or disarm live trading.

    Explicit rather than a toggle: a toggle sent twice by a flaky connection
    ends up in the opposite state to the one the owner chose, and this is the
    setting where that matters most.
    """

    armed: bool


__all__ = [
    "AccountToday",
    "KillSwitchRequest",
    "OpenPosition",
    "PauseRequest",
    "SystemState",
]
