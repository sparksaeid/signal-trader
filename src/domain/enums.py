"""Domain enumerations.

These are the vocabulary of the system and the single source of truth for the
database CHECK constraints: every enum column is stored as ``VARCHAR`` with a
generated CHECK rather than a native PostgreSQL ``ENUM``. Native enums are
awkward to evolve -- ``ALTER TYPE`` is restricted and effectively irreversible in
a migration -- and this vocabulary will grow with every phase. VARCHAR + CHECK
gives the same guarantee and a migration that is a plain drop-and-recreate.

``StrEnum`` throughout, so a value round-trips to and from JSON, log lines and
the API without a conversion layer.
"""

from __future__ import annotations

from enum import StrEnum

# ---------------------------------------------------------------------------
# Identity and system
# ---------------------------------------------------------------------------


class Language(StrEnum):
    FA = "fa"
    EN = "en"


class Role(StrEnum):
    """A user's platform capability. Never a hidden UI tab: checked server-side."""

    USER = "user"
    ADMIN = "admin"


class UserStatus(StrEnum):
    ACTIVE = "active"
    SUSPENDED = "suspended"
    DELETED = "deleted"


class TelegramSessionStatus(StrEnum):
    PENDING = "pending"
    CONNECTED = "connected"
    ERROR = "error"
    REVOKED = "revoked"


class SubscriptionStatus(StrEnum):
    TRIALING = "trialing"
    ACTIVE = "active"
    EXPIRED = "expired"
    SUSPENDED = "suspended"
    CANCELED = "canceled"


class SubscriptionSource(StrEnum):
    TRIAL = "trial"
    ADMIN = "admin"
    PAYMENT = "payment"
    MIGRATION = "migration"


class PaymentMethod(StrEnum):
    MANUAL = "manual"
    CRYPTO = "crypto"


class Mt5LinkStatus(StrEnum):
    PENDING = "pending"
    PROVISIONING = "provisioning"
    CONNECTED = "connected"
    DEGRADED = "degraded"
    REVOKED = "revoked"


class Mt5ConnectorMode(StrEnum):
    """How the MT5 terminal is supplied.

    ``HOSTED`` -- the platform runs a Wine terminal and a bridge worker.
    ``METAAPI`` -- a cloud provider runs the terminal; no local Wine.
    """

    HOSTED = "hosted"
    METAAPI = "metaapi"


class Mt5CommandKind(StrEnum):
    OPEN = "open"
    MODIFY = "modify"
    CLOSE = "close"
    CANCEL = "cancel"
    SYNC_ACCOUNT = "sync_account"
    SYNC_SYMBOLS = "sync_symbols"
    PING = "ping"


class Mt5CommandStatus(StrEnum):
    PENDING = "pending"
    SENT = "sent"
    OK = "ok"
    REJECTED = "rejected"
    ERROR = "error"
    UNKNOWN = "unknown"
    EXPIRED = "expired"


class Mt5EventKind(StrEnum):
    HEARTBEAT = "heartbeat"
    POSITION = "position"
    DEAL = "deal"
    ACCOUNT = "account"
    SYMBOL = "symbol"
    ERROR = "error"


class HealthStatus(StrEnum):
    UNKNOWN = "unknown"
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNHEALTHY = "unhealthy"
    DISABLED = "disabled"


class BreakerState(StrEnum):
    """Circuit breaker around one exchange account's API."""

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


# ---------------------------------------------------------------------------
# Exchange
# ---------------------------------------------------------------------------


class ExchangeCode(StrEnum):
    BINGX = "bingx"
    TOOBIT = "toobit"
    PAPER = "paper"
    MT5 = "mt5"


class VenueKind(StrEnum):
    """The family a venue belongs to.

    ``CRYPTO_PERP`` sizes in contracts on a USDT-margined perpetual;
    ``MT5`` sizes in lots against a broker's contract specification. The two
    share the adapter port and the planner, but not the sizing formula.
    """

    CRYPTO_PERP = "crypto_perp"
    MT5 = "mt5"


class InstrumentKind(StrEnum):
    CRYPTO_PERP = "crypto_perp"
    FOREX = "forex"
    METAL = "metal"
    INDEX = "index"


class Environment(StrEnum):
    LIVE = "live"
    TESTNET = "testnet"
    PAPER = "paper"


class MarginMode(StrEnum):
    ISOLATED = "isolated"
    CROSS = "cross"


class PositionMode(StrEnum):
    ONEWAY = "oneway"
    HEDGE = "hedge"


class BracketMode(StrEnum):
    """How a position's protective orders are held.

    ``NATIVE`` -- the exchange holds the stop, so it survives this process dying.
    ``EMULATED`` -- we hold it, and the position is only as safe as our uptime and
    our price feed. Recorded per trade so a report can never conflate the two, and
    so the UI can badge the difference.
    """

    NATIVE = "native"
    EMULATED = "emulated"


# ---------------------------------------------------------------------------
# Direction and orders
# ---------------------------------------------------------------------------


class Side(StrEnum):
    """Position direction."""

    LONG = "long"
    SHORT = "short"

    @property
    def opposite(self) -> Side:
        return Side.SHORT if self is Side.LONG else Side.LONG

    @property
    def sign(self) -> int:
        """+1 for long, -1 for short. Used by the direction-aware rounding rules."""
        return 1 if self is Side.LONG else -1


class OrderSide(StrEnum):
    """Order direction, which is not position direction: closing a long is a SELL."""

    BUY = "buy"
    SELL = "sell"


class OrderType(StrEnum):
    MARKET = "market"
    LIMIT = "limit"
    STOP_MARKET = "stop_market"
    STOP_LIMIT = "stop_limit"
    TAKE_PROFIT_MARKET = "take_profit_market"
    TAKE_PROFIT_LIMIT = "take_profit_limit"


class OrderPurpose(StrEnum):
    ENTRY = "entry"
    TP = "tp"
    SL = "sl"
    CLOSE = "close"
    REDUCE = "reduce"


class OrderStatus(StrEnum):
    """Lifecycle of one order.

    ``INTENT`` exists because the row is written *before* the request leaves the
    process. ``UNKNOWN`` exists because a timeout after transmit is not a failure
    -- it is an unanswered question that only the exchange can settle, and
    treating it as failure is how the reference projects produced double fills.
    """

    INTENT = "intent"
    SUBMITTING = "submitting"
    SUBMITTED = "submitted"
    OPEN = "open"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    EXPIRED = "expired"
    UNKNOWN = "unknown"
    NOT_PLACED = "not_placed"

    @property
    def is_terminal(self) -> bool:
        return self in TERMINAL_ORDER_STATUSES

    @property
    def is_live(self) -> bool:
        """Could this order still fill?"""
        return self in LIVE_ORDER_STATUSES


TERMINAL_ORDER_STATUSES: frozenset[OrderStatus] = frozenset(
    {
        OrderStatus.FILLED,
        OrderStatus.CANCELLED,
        OrderStatus.REJECTED,
        OrderStatus.EXPIRED,
        OrderStatus.NOT_PLACED,
    }
)

LIVE_ORDER_STATUSES: frozenset[OrderStatus] = frozenset(
    {
        OrderStatus.SUBMITTED,
        OrderStatus.OPEN,
        OrderStatus.PARTIALLY_FILLED,
    }
)

#: Orders the reconciler must settle against the exchange, on startup and on a timer.
UNSETTLED_ORDER_STATUSES: frozenset[OrderStatus] = frozenset(
    {
        OrderStatus.INTENT,
        OrderStatus.SUBMITTING,
        OrderStatus.SUBMITTED,
        OrderStatus.OPEN,
        OrderStatus.PARTIALLY_FILLED,
        OrderStatus.UNKNOWN,
    }
)


# ---------------------------------------------------------------------------
# Trades
# ---------------------------------------------------------------------------


class TradeMode(StrEnum):
    LIVE = "live"
    PAPER = "paper"


class TradeStatus(StrEnum):
    DRAFT = "draft"
    DENIED = "denied"
    PENDING = "pending"
    OPENING = "opening"
    OPEN = "open"
    SCALING_OUT = "scaling_out"
    CLOSING = "closing"
    CLOSED = "closed"
    FAILED = "failed"
    PROTECTION_FAILED = "protection_failed"
    EMERGENCY_CLOSING = "emergency_closing"
    RECONCILING = "reconciling"
    EXPIRED = "expired"
    CANCELLED = "cancelled"
    ERROR = "error"

    @property
    def is_terminal(self) -> bool:
        return self in TERMINAL_TRADE_STATUSES

    @property
    def occupies_slot(self) -> bool:
        """Does this trade hold the one-way position slot for its symbol?

        The predicate behind the partial unique index that makes the
        max-positions race impossible rather than merely unlikely.
        """
        return self in ACTIVE_TRADE_STATUSES


TERMINAL_TRADE_STATUSES: frozenset[TradeStatus] = frozenset(
    {
        TradeStatus.DENIED,
        TradeStatus.CLOSED,
        TradeStatus.FAILED,
        TradeStatus.EXPIRED,
        TradeStatus.CANCELLED,
    }
)

#: A trade in one of these states owns its (account, symbol, side) slot.
#: The database's partial unique index is generated from this set, so changing it
#: requires a migration -- which is the point.
ACTIVE_TRADE_STATUSES: frozenset[TradeStatus] = frozenset(
    {
        TradeStatus.PENDING,
        TradeStatus.OPENING,
        TradeStatus.OPEN,
        TradeStatus.SCALING_OUT,
        TradeStatus.CLOSING,
        TradeStatus.PROTECTION_FAILED,
        TradeStatus.EMERGENCY_CLOSING,
    }
)


class ExitReason(StrEnum):
    TP = "tp"
    SL = "sl"
    TRAILING_SL = "trailing_sl"
    MANUAL = "manual"
    LIQUIDATION = "liquidation"
    EXPIRED = "expired"
    SIGNAL_CLOSE = "signal_close"
    EMERGENCY = "emergency"
    RECONCILED = "reconciled"


class LegKind(StrEnum):
    TP = "tp"
    SL = "sl"
    RUNNER = "runner"


class LegStatus(StrEnum):
    PENDING = "pending"
    ACTIVE = "active"
    FILLED = "filled"
    CANCELLED = "cancelled"
    #: Merged into an adjacent leg because it fell below the exchange minimum.
    SUPERSEDED = "superseded"


# ---------------------------------------------------------------------------
# Risk configuration
# ---------------------------------------------------------------------------


class RiskMode(StrEnum):
    """How the risk budget for one trade is determined.

    Only ``FIXED_USD`` and ``PERCENT_BALANCE`` are true risk-per-trade modes,
    where size follows from the stop distance. The other two size by notional and
    have their implied risk checked afterwards -- which is the correct place for
    that check, since sizing by notional while ignoring the stop is exactly the
    defect this project exists to avoid repeating.
    """

    FIXED_QTY = "fixed_qty"
    FIXED_USD = "fixed_usd"
    PERCENT_BALANCE = "percent_balance"
    FIXED_MARGIN = "fixed_margin"


class LeverageMode(StrEnum):
    FIXED = "fixed"
    FROM_SIGNAL = "from_signal"
    FROM_SIGNAL_CAPPED = "from_signal_capped"


class EntryMode(StrEnum):
    """What to do with a signal listing several entries, or an entry zone."""

    FIRST_ONLY = "first_only"
    AVERAGE = "average"
    LADDER = "ladder"


class EntryOrderType(StrEnum):
    MARKET = "market"
    LIMIT = "limit"
    LIMIT_THEN_MARKET = "limit_then_market"


class OnInsufficientMargin(StrEnum):
    SHRINK = "shrink"
    DENY = "deny"


class OnEdit(StrEnum):
    """What to do when a channel edits a message we already acted on."""

    IGNORE = "ignore"
    AMEND = "amend"
    REPLACE = "replace"


class OnUnprotected(StrEnum):
    """What to do when a position has no confirmed stop and cannot get one."""

    CLOSE = "close"
    ALERT_ONLY = "alert_only"


class SideFilter(StrEnum):
    BOTH = "both"
    LONG_ONLY = "long_only"
    SHORT_ONLY = "short_only"


# ---------------------------------------------------------------------------
# Ingestion and parsing
# ---------------------------------------------------------------------------


class ChannelMode(StrEnum):
    """Whether a channel's signals reach real money.

    Not a behaviour flag -- an *account selector*. ``MONITORING`` routes the
    channel's signals to the demo account, ``TRADING`` to the live one, and the
    executor does exactly the same thing either way. That is the point: the code
    path that has run for a fortnight on demo is the code path that goes live,
    rather than a sibling of it that has never been exercised.

    It replaces an earlier design in which monitoring meant "do everything
    except place the order". That version simulated, and a simulator can only
    ever confirm that it agrees with the executor. The demo venue enforces real
    tick and lot rules, really rejects orders, really holds stops, and has real
    latency -- with money that does not exist.
    """

    MONITORING = "monitoring"
    TRADING = "trading"


class ChannelKind(StrEnum):
    CHANNEL = "channel"
    GROUP = "group"
    SUPERGROUP = "supergroup"
    USER = "user"


class RawMessageStatus(StrEnum):
    RECEIVED = "received"
    PARSING = "parsing"
    PARSED = "parsed"
    #: Failed the cheap pre-filter, or the channel is off: never reached the LLM.
    IGNORED = "ignored"
    FAILED = "failed"
    #: A sibling of an album whose caption was folded into the first message.
    ALBUM_MEMBER = "album_member"


class SignalType(StrEnum):
    OPEN = "open"
    CLOSE = "close"
    PARTIAL_CLOSE = "partial_close"
    UPDATE_SL = "update_sl"
    UPDATE_TP = "update_tp"
    CANCEL = "cancel"
    #: The result of an earlier signal -- a target hit, a stop hit, a weekly
    #: tally. The commonest post in these channels after chat, and v2 had no
    #: word for it, so it was read as a new signal missing its direction.
    REPORT = "report"
    UNKNOWN = "unknown"


class ParserKind(StrEnum):
    REGEX = "regex"
    LLM = "llm"
    HYBRID = "hybrid"
    MANUAL = "manual"


class TargetKind(StrEnum):
    ENTRY = "entry"
    TP = "tp"


# ---------------------------------------------------------------------------
# Notifications and audit
# ---------------------------------------------------------------------------


class NotificationKind(StrEnum):
    SIGNAL_RECEIVED = "signal_received"
    SIGNAL_DENIED = "signal_denied"
    #: A signal the parser refused (no stop, contradictory numbers) or that the
    #: routing could not place (channel off, no account, live not armed). These
    #: were the largest silent class in the system: the reason lived on the
    #: signal row and the owner's phone said nothing -- which is exactly how "the
    #: test channel does not work" gets reported while the bot is behaving.
    SIGNAL_REJECTED = "signal_rejected"
    ORDERS_REGISTERED = "orders_registered"
    POSITION_OPENED = "position_opened"
    TP_HIT = "tp_hit"
    SL_HIT = "sl_hit"
    TRAILING_MOVED = "trailing_moved"
    POSITION_CLOSED = "position_closed"
    #: A resting entry that ended without filling: the owner cancelled it, or the
    #: signal's deadline passed. Without it the chat said "orders registered" and
    #: then nothing, for ever -- the owner could not tell a cancelled order from
    #: one still waiting.
    ENTRY_WITHDRAWN = "entry_withdrawn"
    #: A channel edited a signal this system had already acted on, and the
    #: trade was changed to match (or re-planned).
    SIGNAL_AMENDED = "signal_amended"
    ORDER_FAILED = "order_failed"
    PROTECTION_FAILED = "protection_failed"
    ACCOUNT_UNHEALTHY = "account_unhealthy"
    KILL_SWITCH = "kill_switch"
    DAILY_SUMMARY = "daily_summary"
    SYSTEM_ERROR = "system_error"


#: The kinds the owner may switch off.
#:
#: Everything *not* in here is one that says money is at risk right now --
#: ``PROTECTION_FAILED`` is a position with no stop the venue will honour,
#: ``KILL_SWITCH`` and ``SYSTEM_ERROR`` are the bot telling you it has stopped
#: or broken, ``ACCOUNT_UNHEALTHY`` is a venue that has stopped answering.
#: A settings screen that offered to silence those would be offering to disable
#: the alarm this system's whole observability phase was built around, and the
#: owner would find out from their balance instead.
#:
#: ``SIGNAL_RECEIVED`` is not here because nothing sends it -- the parse worker
#: tells the Mini App through the hub instead, so a message per channel post
#: does not reach the owner's phone. Offering a switch for it put a toggle on
#: the settings screen that governed nothing.
SILENCEABLE: frozenset[str] = frozenset(
    {
        NotificationKind.SIGNAL_DENIED,
        NotificationKind.SIGNAL_REJECTED,
        NotificationKind.ORDERS_REGISTERED,
        NotificationKind.POSITION_OPENED,
        NotificationKind.TP_HIT,
        NotificationKind.SL_HIT,
        NotificationKind.TRAILING_MOVED,
        NotificationKind.POSITION_CLOSED,
        NotificationKind.ENTRY_WITHDRAWN,
        NotificationKind.SIGNAL_AMENDED,
        NotificationKind.ORDER_FAILED,
        NotificationKind.DAILY_SUMMARY,
    }
)


class NotificationTransport(StrEnum):
    TELEGRAM = "telegram"
    WEBSOCKET = "websocket"


class OutboxStatus(StrEnum):
    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"
    #: Exhausted its retries. Needs a human; never retried automatically.
    DEAD = "dead"


class AuditActor(StrEnum):
    OWNER = "owner"
    ADMIN = "admin"
    SYSTEM = "system"
    RECONCILER = "reconciler"
    EXCHANGE = "exchange"
