"""The words for every code the owner will see, in both languages.

Same shape and same reasoning as :mod:`src.domain.deny`: a code travels through
the system and is translated at the edge, never at the raise site. The catalogue
is exhaustive on purpose -- ``tests/unit/test_notification_labels.py`` checks
each table against its enum, so adding an exit reason without its two sentences
fails the build instead of surfacing as ``trailing_sl`` on the owner's phone.

Persian first, because the owner reads Persian.

**The module lives under ``notifications/`` and outgrew that in phase 7.** It is
now the project's whole label catalogue: the bot reads it, and so does
``GET /api/v1/meta/enums``, which is what stops the Mini App from carrying a
second copy of these tables in TypeScript. Two tables for one vocabulary, kept in
sync by hand, is the defect this project has named in three other places. The
name is left alone rather than moved, because a rename that touches every
notification import buys nothing this docstring does not.
"""

from __future__ import annotations

from src.domain.enums import (
    AuditActor,
    BracketMode,
    BreakerState,
    ChannelKind,
    ChannelMode,
    EntryMode,
    EntryOrderType,
    Environment,
    ExchangeCode,
    ExitReason,
    HealthStatus,
    Language,
    LegKind,
    LegStatus,
    LeverageMode,
    MarginMode,
    NotificationKind,
    OnEdit,
    OnInsufficientMargin,
    OnUnprotected,
    OrderPurpose,
    OrderStatus,
    OrderType,
    ParserKind,
    PositionMode,
    RawMessageStatus,
    RiskMode,
    Side,
    SideFilter,
    SignalType,
    TargetKind,
    TradeMode,
    TradeStatus,
)

Table = dict[str, dict[Language, str]]


def _t(fa: str, en: str) -> dict[Language, str]:
    return {Language.FA: fa, Language.EN: en}


#: Direction. The English word is kept in the Persian label because that is what
#: the exchange's own app shows and what the channels write.
SIDE: Table = {
    Side.LONG: _t("خرید / Long", "Long"),
    Side.SHORT: _t("فروش / Short", "Short"),
}

#: How a position ended. The distinction that matters most is the third one: a
#: stop that had trailed into profit is not a loss, and calling both "حد ضرر"
#: would report a winning trade as a losing one.
EXIT_REASON: Table = {
    ExitReason.TP: _t("رسیدن به هدف", "Target reached"),
    ExitReason.SL: _t("خوردن حد ضرر", "Stop-loss hit"),
    ExitReason.TRAILING_SL: _t("حد ضرر متحرک", "Trailing stop hit"),
    ExitReason.MANUAL: _t("بستن دستی", "Closed by hand"),
    ExitReason.LIQUIDATION: _t("لیکویید شدن", "Liquidated"),
    ExitReason.EXPIRED: _t("انقضای سیگنال", "Signal expired"),
    ExitReason.SIGNAL_CLOSE: _t("دستور بستن از کانال", "Close instruction from the channel"),
    ExitReason.EMERGENCY: _t("بستن اضطراری", "Emergency close"),
    ExitReason.RECONCILED: _t("تطبیق با مقصد معامله", "Settled against the venue"),
}

TRADE_STATUS: Table = {
    TradeStatus.DRAFT: _t("پیش‌نویس", "Draft"),
    TradeStatus.DENIED: _t("رد شده", "Denied"),
    TradeStatus.PENDING: _t("در انتظار ورود", "Waiting to enter"),
    TradeStatus.OPENING: _t("در حال باز شدن", "Opening"),
    TradeStatus.OPEN: _t("باز", "Open"),
    TradeStatus.SCALING_OUT: _t("در حال خروج پله‌ای", "Scaling out"),
    TradeStatus.CLOSING: _t("در حال بستن", "Closing"),
    TradeStatus.CLOSED: _t("بسته شده", "Closed"),
    TradeStatus.FAILED: _t("ناموفق", "Failed"),
    TradeStatus.PROTECTION_FAILED: _t("بدون حفاظت", "Unprotected"),
    TradeStatus.EMERGENCY_CLOSING: _t("بستن اضطراری", "Emergency closing"),
    TradeStatus.RECONCILING: _t("در حال تطبیق", "Reconciling"),
    TradeStatus.EXPIRED: _t("منقضی", "Expired"),
    TradeStatus.CANCELLED: _t("لغو شده", "Cancelled"),
    TradeStatus.ERROR: _t("خطا", "Error"),
}

CHANNEL_MODE: Table = {
    ChannelMode.MONITORING: _t("پایش", "Monitoring"),
    ChannelMode.TRADING: _t("معامله", "Trading"),
}

ENVIRONMENT: Table = {
    Environment.LIVE: _t("واقعی", "Live"),
    Environment.TESTNET: _t("دمو", "Demo"),
    Environment.PAPER: _t("کاغذی", "Paper"),
}

HEALTH: Table = {
    HealthStatus.UNKNOWN: _t("نامشخص", "Unknown"),
    HealthStatus.HEALTHY: _t("سالم", "Healthy"),
    HealthStatus.DEGRADED: _t("نیمه‌سالم", "Degraded"),
    HealthStatus.UNHEALTHY: _t("خراب", "Unhealthy"),
    HealthStatus.DISABLED: _t("غیرفعال", "Disabled"),
}

#: The first line of every notification. Kept out of the templates so that the
#: subject of a message and the body of it cannot drift apart, and so a glance at
#: this table shows what the owner's phone can say.
TITLE: Table = {
    NotificationKind.SIGNAL_RECEIVED: _t("سیگنال جدید", "New signal"),
    NotificationKind.SIGNAL_DENIED: _t("سیگنال رد شد", "Signal denied"),
    NotificationKind.SIGNAL_REJECTED: _t("سیگنال معامله نشد", "Signal not traded"),
    NotificationKind.ORDERS_REGISTERED: _t("سفارش ثبت شد", "Orders registered"),
    NotificationKind.POSITION_OPENED: _t("پوزیشن باز شد", "Position opened"),
    NotificationKind.TP_HIT: _t("هدف خورد", "Target hit"),
    NotificationKind.SL_HIT: _t("حد ضرر خورد", "Stop-loss hit"),
    NotificationKind.TRAILING_MOVED: _t("حد ضرر جابه‌جا شد", "Stop moved"),
    NotificationKind.POSITION_CLOSED: _t("پوزیشن بسته شد", "Position closed"),
    NotificationKind.ENTRY_WITHDRAWN: _t("سفارش ورود لغو شد", "Entry withdrawn"),
    NotificationKind.SIGNAL_AMENDED: _t("سیگنال ویرایش شد", "Signal edited"),
    NotificationKind.ORDER_FAILED: _t("سفارش ناموفق", "Order failed"),
    NotificationKind.PROTECTION_FAILED: _t("پوزیشن بدون حفاظت", "Position unprotected"),
    NotificationKind.ACCOUNT_UNHEALTHY: _t("مشکل در حساب", "Account problem"),
    NotificationKind.KILL_SWITCH: _t("کلید توقف", "Kill switch"),
    NotificationKind.DAILY_SUMMARY: _t("گزارش روزانه", "Daily summary"),
    NotificationKind.SYSTEM_ERROR: _t("خطای سیستم", "System error"),
}

#: The emoji each kind leads with. A separate table from :data:`TITLE` because
#: this one is about triage: the owner is scrolling a notification shade and the
#: glyph is the only thing read before the decision to open it.
ICON: dict[str, str] = {
    NotificationKind.SIGNAL_RECEIVED: "📩",
    NotificationKind.SIGNAL_DENIED: "🚫",
    NotificationKind.SIGNAL_REJECTED: "🔇",
    NotificationKind.ORDERS_REGISTERED: "📝",
    NotificationKind.POSITION_OPENED: "🟢",
    NotificationKind.TP_HIT: "🎯",
    NotificationKind.SL_HIT: "🛑",
    NotificationKind.TRAILING_MOVED: "🔒",
    NotificationKind.POSITION_CLOSED: "🏁",
    NotificationKind.ENTRY_WITHDRAWN: "✖️",
    NotificationKind.SIGNAL_AMENDED: "✏️",
    NotificationKind.ORDER_FAILED: "⚠️",
    NotificationKind.PROTECTION_FAILED: "🚨",
    NotificationKind.ACCOUNT_UNHEALTHY: "🏥",
    NotificationKind.KILL_SWITCH: "⛔",
    NotificationKind.DAILY_SUMMARY: "📊",
    NotificationKind.SYSTEM_ERROR: "🐞",
}


# ---------------------------------------------------------------------------
# Orders and legs -- the vocabulary of a trade's timeline
# ---------------------------------------------------------------------------

#: ``INTENT`` and ``UNKNOWN`` get sentences rather than words, because they are
#: the two an owner will not guess. An order can exist in our database and not at
#: the venue; and a timeout after transmit is an unanswered question, not a
#: failure -- treating it as failure is how the reference projects double-filled.
ORDER_STATUS: Table = {
    OrderStatus.INTENT: _t("ثبت‌شده نزد ما، هنوز ارسال نشده", "Recorded here, not yet sent"),
    OrderStatus.SUBMITTING: _t("در حال ارسال", "Sending"),
    OrderStatus.SUBMITTED: _t("ارسال شد", "Sent"),
    OrderStatus.OPEN: _t("باز در مقصد معامله", "Open at the venue"),
    OrderStatus.PARTIALLY_FILLED: _t("بخشی پر شد", "Partially filled"),
    OrderStatus.FILLED: _t("پر شد", "Filled"),
    OrderStatus.CANCELLED: _t("لغو شد", "Cancelled"),
    OrderStatus.REJECTED: _t("مقصد معامله رد کرد", "Rejected by the venue"),
    OrderStatus.EXPIRED: _t("منقضی شد", "Expired"),
    OrderStatus.UNKNOWN: _t("نامشخص — مقصد معامله پاسخ نداد", "Unknown - the venue did not answer"),
    OrderStatus.NOT_PLACED: _t("هرگز ارسال نشد", "Never placed"),
}

ORDER_TYPE: Table = {
    OrderType.MARKET: _t("بازار", "Market"),
    OrderType.LIMIT: _t("محدود", "Limit"),
    OrderType.STOP_MARKET: _t("حد ضرر بازاری", "Stop market"),
    OrderType.STOP_LIMIT: _t("حد ضرر محدود", "Stop limit"),
    OrderType.TAKE_PROFIT_MARKET: _t("حد سود بازاری", "Take-profit market"),
    OrderType.TAKE_PROFIT_LIMIT: _t("حد سود محدود", "Take-profit limit"),
}

ORDER_PURPOSE: Table = {
    OrderPurpose.ENTRY: _t("ورود", "Entry"),
    OrderPurpose.TP: _t("حد سود", "Take-profit"),
    OrderPurpose.SL: _t("حد ضرر", "Stop-loss"),
    OrderPurpose.CLOSE: _t("بستن", "Close"),
    OrderPurpose.REDUCE: _t("کاهش حجم", "Reduce"),
}

LEG_KIND: Table = {
    LegKind.TP: _t("هدف سود", "Target"),
    LegKind.SL: _t("حد ضرر", "Stop"),
    LegKind.RUNNER: _t("باقی‌مانده", "Runner"),
}

LEG_STATUS: Table = {
    LegStatus.PENDING: _t("در انتظار", "Pending"),
    LegStatus.ACTIVE: _t("فعال", "Active"),
    LegStatus.FILLED: _t("پر شد", "Filled"),
    LegStatus.CANCELLED: _t("لغو شد", "Cancelled"),
    LegStatus.SUPERSEDED: _t("در پله‌ی مجاور ادغام شد", "Merged into an adjacent leg"),
}

#: Where the protective orders actually live. The single most important badge on
#: a position card: one of these survives this process dying and the other does
#: not.
BRACKET_MODE: Table = {
    BracketMode.NATIVE: _t("نزد مقصد معامله", "Held by the venue"),
    BracketMode.EMULATED: _t("نزد ربات", "Held by the bot"),
}

TRADE_MODE: Table = {
    TradeMode.LIVE: _t("واقعی", "Live"),
    TradeMode.PAPER: _t("کاغذی", "Paper"),
}


# ---------------------------------------------------------------------------
# Signals and ingestion
# ---------------------------------------------------------------------------

SIGNAL_TYPE: Table = {
    SignalType.OPEN: _t("ورود", "Open"),
    SignalType.CLOSE: _t("بستن", "Close"),
    SignalType.PARTIAL_CLOSE: _t("بستن بخشی", "Partial close"),
    SignalType.UPDATE_SL: _t("تغییر حد ضرر", "Move the stop"),
    SignalType.UPDATE_TP: _t("تغییر حد سود", "Move a target"),
    SignalType.CANCEL: _t("لغو", "Cancel"),
    SignalType.REPORT: _t("گزارش نتیجه", "Result report"),
    SignalType.UNKNOWN: _t("نامشخص", "Unknown"),
}

PARSER_KIND: Table = {
    ParserKind.REGEX: _t("الگو", "Pattern"),
    ParserKind.LLM: _t("مدل زبانی", "Language model"),
    ParserKind.HYBRID: _t("ترکیبی", "Both"),
    ParserKind.MANUAL: _t("دستی", "By hand"),
}

TARGET_KIND: Table = {
    TargetKind.ENTRY: _t("ورود", "Entry"),
    TargetKind.TP: _t("هدف", "Target"),
}

RAW_MESSAGE_STATUS: Table = {
    RawMessageStatus.RECEIVED: _t("دریافت شد", "Received"),
    RawMessageStatus.PARSING: _t("در حال تحلیل", "Parsing"),
    RawMessageStatus.PARSED: _t("تحلیل شد", "Parsed"),
    RawMessageStatus.IGNORED: _t("سیگنال نبود", "Not a signal"),
    RawMessageStatus.FAILED: _t("تحلیل ناموفق", "Parsing failed"),
    RawMessageStatus.ALBUM_MEMBER: _t("بخشی از یک آلبوم", "Part of an album"),
}

CHANNEL_KIND: Table = {
    ChannelKind.CHANNEL: _t("کانال", "Channel"),
    ChannelKind.GROUP: _t("گروه", "Group"),
    ChannelKind.SUPERGROUP: _t("سوپرگروه", "Supergroup"),
    ChannelKind.USER: _t("کاربر", "User"),
}


# ---------------------------------------------------------------------------
# Risk configuration -- every one of these is a control in the settings tab
# ---------------------------------------------------------------------------

#: Only the middle two are true risk-per-trade modes, where size follows from the
#: stop distance. The labels say so, because choosing the wrong one silently
#: turns a risk setting into a size setting.
RISK_MODE: Table = {
    RiskMode.FIXED_QTY: _t("حجم ثابت", "Fixed quantity"),
    RiskMode.FIXED_USD: _t("ریسک دلاری ثابت", "Fixed risk in USDT"),
    RiskMode.PERCENT_BALANCE: _t("درصدی از موجودی", "Percent of balance"),
    RiskMode.FIXED_MARGIN: _t("مارجین ثابت", "Fixed margin"),
}

LEVERAGE_MODE: Table = {
    LeverageMode.FIXED: _t("ثابت", "Fixed"),
    LeverageMode.FROM_SIGNAL: _t("از سیگنال", "From the signal"),
    LeverageMode.FROM_SIGNAL_CAPPED: _t("از سیگنال، با سقف", "From the signal, capped"),
}

ENTRY_MODE: Table = {
    EntryMode.FIRST_ONLY: _t("فقط قیمت اول", "First price only"),
    EntryMode.AVERAGE: _t("میانگین بازه", "Average of the zone"),
    EntryMode.LADDER: _t("پله‌ای", "Ladder"),
}

ENTRY_ORDER_TYPE: Table = {
    EntryOrderType.MARKET: _t("بازار", "Market"),
    EntryOrderType.LIMIT: _t("محدود", "Limit"),
    EntryOrderType.LIMIT_THEN_MARKET: _t("محدود، بعد بازار", "Limit, then market"),
}

ON_INSUFFICIENT_MARGIN: Table = {
    OnInsufficientMargin.SHRINK: _t("حجم را کوچک کن", "Shrink the size"),
    OnInsufficientMargin.DENY: _t("معامله را رد کن", "Deny the trade"),
}

ON_EDIT: Table = {
    OnEdit.IGNORE: _t("نادیده بگیر", "Ignore it"),
    OnEdit.AMEND: _t("اصلاح کن", "Amend the trade"),
    OnEdit.REPLACE: _t("جایگزین کن", "Replace the trade"),
}

ON_UNPROTECTED: Table = {
    OnUnprotected.CLOSE: _t("پوزیشن را ببند", "Close the position"),
    OnUnprotected.ALERT_ONLY: _t("فقط هشدار بده", "Only raise an alert"),
}

SIDE_FILTER: Table = {
    SideFilter.BOTH: _t("هر دو جهت", "Both directions"),
    SideFilter.LONG_ONLY: _t("فقط خرید", "Long only"),
    SideFilter.SHORT_ONLY: _t("فقط فروش", "Short only"),
}


# ---------------------------------------------------------------------------
# Accounts
# ---------------------------------------------------------------------------

EXCHANGE: Table = {
    ExchangeCode.BINGX: _t("BingX", "BingX"),
    ExchangeCode.TOOBIT: _t("Toobit", "Toobit"),
    ExchangeCode.PAPER: _t("شبیه‌ساز کاغذی", "Paper simulator"),
    ExchangeCode.MT5: _t("متاتریدر ۵", "MetaTrader 5"),
}

MARGIN_MODE: Table = {
    MarginMode.ISOLATED: _t("ایزوله", "Isolated"),
    MarginMode.CROSS: _t("کراس", "Cross"),
}

POSITION_MODE: Table = {
    PositionMode.ONEWAY: _t("یک‌طرفه", "One-way"),
    PositionMode.HEDGE: _t("دوطرفه (هج)", "Hedge"),
}

#: The circuit breaker around one account's API. ``OPEN`` is the counter-
#: intuitive one -- an open circuit means calls are *blocked* -- so the label
#: says what it means rather than what it is called.
BREAKER: Table = {
    BreakerState.CLOSED: _t("عادی", "Normal"),
    BreakerState.OPEN: _t("قطع — تماس‌ها متوقف است", "Tripped - calls are blocked"),
    BreakerState.HALF_OPEN: _t("در حال تست اتصال", "Testing the connection"),
}


# ---------------------------------------------------------------------------
# Misc
# ---------------------------------------------------------------------------

AUDIT_ACTOR: Table = {
    AuditActor.OWNER: _t("مالک", "Owner"),
    AuditActor.ADMIN: _t("مدیر", "Admin"),
    AuditActor.SYSTEM: _t("سیستم", "System"),
    AuditActor.RECONCILER: _t("تطبیق‌گر", "Reconciler"),
    AuditActor.EXCHANGE: _t("صرافی", "Exchange"),
}

LANGUAGE: Table = {
    Language.FA: _t("فارسی", "Persian"),
    Language.EN: _t("انگلیسی", "English"),
}


def label(table: Table, key: object, language: Language = Language.FA) -> str:
    """The sentence for a code, falling back to the code itself.

    A missing entry is a build failure, so this fallback is for the impossible
    case -- and it returns something showable rather than raising in front of
    the owner.
    """
    if key is None:
        return ""
    return table.get(str(key), {}).get(language, str(key))


__all__ = [
    "AUDIT_ACTOR",
    "BRACKET_MODE",
    "BREAKER",
    "CHANNEL_KIND",
    "CHANNEL_MODE",
    "ENTRY_MODE",
    "ENTRY_ORDER_TYPE",
    "ENVIRONMENT",
    "EXCHANGE",
    "EXIT_REASON",
    "HEALTH",
    "ICON",
    "LANGUAGE",
    "LEG_KIND",
    "LEG_STATUS",
    "LEVERAGE_MODE",
    "MARGIN_MODE",
    "ON_EDIT",
    "ON_INSUFFICIENT_MARGIN",
    "ON_UNPROTECTED",
    "ORDER_PURPOSE",
    "ORDER_STATUS",
    "ORDER_TYPE",
    "PARSER_KIND",
    "POSITION_MODE",
    "RAW_MESSAGE_STATUS",
    "RISK_MODE",
    "SIDE",
    "SIDE_FILTER",
    "SIGNAL_TYPE",
    "TARGET_KIND",
    "TITLE",
    "TRADE_MODE",
    "TRADE_STATUS",
    "Table",
    "label",
]
