"""Why a signal was not traded -- as a stable code, in both languages.

Every refusal in this system produces one of these. That matters more than it
looks: "why didn't it trade?" is the question the owner will ask most often, and
the reference project answered it with a log line, in English, that had already
scrolled away.

So a deny code is:

* **stable** -- it is written to `trade.deny_reason` and read back by reports
  months later, which means renaming one is a migration, not a refactor;
* **localised at the edge**, not at the raise site. The code travels through the
  system; the Persian or English sentence is looked up when it is shown;
* **specific enough to act on**. "Denied" is useless. "The daily stop-loss limit
  of 3 was already reached" tells the owner whether to change a setting, wait
  until tomorrow, or look for a bug.

The catalogue is exhaustive on purpose: :data:`LABELS` is checked against the
enum by a test, so adding a code without its two labels fails the build rather
than surfacing as an untranslated code in the app.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from src.domain.enums import Language


class DenyCode(StrEnum):
    """Every reason this system refuses to open a trade."""

    # -- system-wide -------------------------------------------------------
    KILL_SWITCH = "kill_switch"
    TRADING_DISABLED = "trading_disabled"
    SOFT_PAUSED = "soft_paused"

    # -- account -----------------------------------------------------------
    ACCOUNT_DISABLED = "account_disabled"
    ACCOUNT_UNHEALTHY = "account_unhealthy"
    BREAKER_OPEN = "breaker_open"
    SUBSCRIPTION_INACTIVE = "subscription_inactive"
    BRIDGE_UNAVAILABLE = "bridge_unavailable"
    VENUE_CAPABILITY_MISSING = "venue_capability_missing"
    INSTRUMENT_UNSUPPORTED = "instrument_unsupported"
    VOLUME_BELOW_MINIMUM = "volume_below_minimum"

    # -- the signal itself -------------------------------------------------
    NOT_ACTIONABLE = "not_actionable"
    UNKNOWN_SYMBOL = "unknown_symbol"
    SYMBOL_NOT_ALLOWED = "symbol_not_allowed"
    SYMBOL_BLOCKED = "symbol_blocked"
    SIDE_FILTERED = "side_filtered"
    SIGNAL_TOO_OLD = "signal_too_old"
    SIGNAL_EXPIRED = "signal_expired"
    DUPLICATE_SIGNAL = "duplicate_signal"
    LOW_CONFIDENCE = "low_confidence"
    #: A market signal the market has already left: through its stop, at its
    #: first target, or too far past the price the channel wrote.
    PRICE_MOVED = "price_moved"

    # -- timing ------------------------------------------------------------
    OUTSIDE_TRADE_WINDOW = "outside_trade_window"
    WEEKDAY_NOT_ALLOWED = "weekday_not_allowed"
    SYMBOL_COOLDOWN = "symbol_cooldown"

    # -- daily budget ------------------------------------------------------
    DAILY_SL_LIMIT = "daily_sl_limit"
    DAILY_LOSS_LIMIT = "daily_loss_limit"
    DAILY_PROFIT_TARGET = "daily_profit_target"

    # -- exposure ----------------------------------------------------------
    MAX_OPEN_POSITIONS = "max_open_positions"
    MAX_OPEN_PER_SYMBOL = "max_open_per_symbol"
    POSITION_ALREADY_OPEN = "position_already_open"
    MAX_TOTAL_NOTIONAL = "max_total_notional"
    MAX_POSITION_NOTIONAL = "max_position_notional"

    # -- sizing ------------------------------------------------------------
    NO_ENTRIES = "no_entries"
    #: A market entry whose venue would not name a live price. Distinct from
    #: NO_ENTRIES: the signal may carry a written entry, but a market order
    #: cannot be sized against a zero quote.
    NO_MARKET_PRICE = "no_market_price"
    INVALID_STOP = "invalid_stop"
    #: The venue's symbol spec has no usable tick value, so a lot's risk cannot
    #: be measured. A setup problem, not a wrong-side stop.
    TICK_VALUE_MISSING = "tick_value_missing"
    STOP_TOO_WIDE = "stop_too_wide"
    STOP_TOO_TIGHT = "stop_too_tight"
    TARGETS_INCONSISTENT = "targets_inconsistent"
    BELOW_MIN_NOTIONAL = "below_min_notional"
    ABOVE_MAX_QTY = "above_max_qty"
    RISK_EXCEEDED = "risk_exceeded"
    INSUFFICIENT_MARGIN = "insufficient_margin"
    LEVERAGE_TOO_HIGH = "leverage_too_high"
    NO_BALANCE = "no_balance"

    # -- the catch-all that must never be silent ---------------------------
    #: A gate raised instead of answering. Denying is the only safe reading:
    #: a check that could not be evaluated has not passed.
    GATE_ERROR = "gate_error"


#: Persian first, because the owner reads Persian.
LABELS: dict[DenyCode, dict[Language, str]] = {
    DenyCode.KILL_SWITCH: {
        Language.FA: "کلید توقف اضطراری فعال است",
        Language.EN: "The kill switch is engaged",
    },
    DenyCode.TRADING_DISABLED: {
        Language.FA: "معامله در تنظیمات سیستم خاموش است",
        Language.EN: "Trading is switched off in system settings",
    },
    DenyCode.SOFT_PAUSED: {
        Language.FA: "سیستم موقتاً متوقف شده است",
        Language.EN: "Trading is temporarily paused",
    },
    DenyCode.ACCOUNT_DISABLED: {
        Language.FA: "این حساب غیرفعال است",
        Language.EN: "This account is disabled",
    },
    DenyCode.ACCOUNT_UNHEALTHY: {
        Language.FA: "وضعیت حساب سالم نیست",
        Language.EN: "The account is not healthy",
    },
    DenyCode.BREAKER_OPEN: {
        Language.FA: "ارتباط با صرافی قطع شده و مدار حفاظتی باز است",
        Language.EN: "The circuit breaker is open after repeated exchange failures",
    },
    DenyCode.SUBSCRIPTION_INACTIVE: {
        Language.FA: "اشتراک شما فعال نیست",
        Language.EN: "The subscription is not active",
    },
    DenyCode.BRIDGE_UNAVAILABLE: {
        Language.FA: "اتصال ترمینال متاتریدر در دسترس نیست",
        Language.EN: "The MetaTrader terminal link is unavailable",
    },
    DenyCode.VENUE_CAPABILITY_MISSING: {
        Language.FA: "این صرافی این قابلیت را ندارد",
        Language.EN: "The venue does not support this capability",
    },
    DenyCode.INSTRUMENT_UNSUPPORTED: {
        Language.FA: "این نماد برای این حساب پشتیبانی نمی‌شود",
        Language.EN: "This instrument is not supported on this account",
    },
    DenyCode.VOLUME_BELOW_MINIMUM: {
        Language.FA: "حجم محاسبه‌شده کمتر از حداقل بروکر است",
        Language.EN: "The sized volume is below the broker minimum",
    },
    DenyCode.NOT_ACTIONABLE: {
        Language.FA: "سیگنال قابل اجرا نیست",
        Language.EN: "The signal is not actionable",
    },
    DenyCode.UNKNOWN_SYMBOL: {
        Language.FA: "این نماد روی مقصد معامله وجود ندارد",
        Language.EN: "The exchange does not list this symbol",
    },
    DenyCode.SYMBOL_NOT_ALLOWED: {
        Language.FA: "این نماد در فهرست مجاز نیست",
        Language.EN: "This symbol is not on the allow list",
    },
    DenyCode.SYMBOL_BLOCKED: {
        Language.FA: "این نماد مسدود شده است",
        Language.EN: "This symbol is blocked",
    },
    DenyCode.SIDE_FILTERED: {
        Language.FA: "جهت این معامله در تنظیمات مجاز نیست",
        Language.EN: "This trade direction is filtered out",
    },
    DenyCode.SIGNAL_TOO_OLD: {
        Language.FA: "سیگنال قدیمی‌تر از حد مجاز است",
        Language.EN: "The signal is older than the allowed age",
    },
    DenyCode.SIGNAL_EXPIRED: {
        Language.FA: "مهلت این سیگنال گذشته است",
        Language.EN: "The signal has expired",
    },
    DenyCode.DUPLICATE_SIGNAL: {
        Language.FA: "این سیگنال تکراری است",
        Language.EN: "This signal is a duplicate",
    },
    DenyCode.LOW_CONFIDENCE: {
        Language.FA: "اطمینان تحلیل سیگنال پایین است",
        Language.EN: "The parser's confidence is too low",
    },
    DenyCode.PRICE_MOVED: {
        Language.FA: "قیمت از محدوده‌ی سیگنال خارج شده است",
        Language.EN: "The price has already left the signal's range",
    },
    DenyCode.OUTSIDE_TRADE_WINDOW: {
        Language.FA: "خارج از بازه‌ی ساعتی معامله",
        Language.EN: "Outside the configured trading hours",
    },
    DenyCode.WEEKDAY_NOT_ALLOWED: {
        Language.FA: "این روز هفته برای معامله انتخاب نشده است",
        Language.EN: "This weekday is not enabled for trading",
    },
    DenyCode.SYMBOL_COOLDOWN: {
        Language.FA: "این نماد هنوز در فاصله‌ی استراحت است",
        Language.EN: "This symbol is still in its cooldown period",
    },
    DenyCode.DAILY_SL_LIMIT: {
        Language.FA: "سقف تعداد حد ضرر روزانه پر شده است",
        Language.EN: "The daily stop-loss limit has been reached",
    },
    DenyCode.DAILY_LOSS_LIMIT: {
        Language.FA: "سقف زیان روزانه پر شده است",
        Language.EN: "The daily loss limit has been reached",
    },
    DenyCode.DAILY_PROFIT_TARGET: {
        Language.FA: "هدف سود روزانه محقق شده است",
        Language.EN: "The daily profit target has been met",
    },
    DenyCode.MAX_OPEN_POSITIONS: {
        Language.FA: "سقف تعداد پوزیشن باز پر است",
        Language.EN: "The maximum number of open positions is reached",
    },
    DenyCode.MAX_OPEN_PER_SYMBOL: {
        Language.FA: "سقف پوزیشن باز برای این نماد پر است",
        Language.EN: "The per-symbol open position limit is reached",
    },
    DenyCode.POSITION_ALREADY_OPEN: {
        Language.FA: "روی این نماد و جهت، پوزیشن باز وجود دارد",
        Language.EN: "A position is already open on this symbol and side",
    },
    DenyCode.MAX_TOTAL_NOTIONAL: {
        Language.FA: "سقف ارزش کل پوزیشن‌ها پر است",
        Language.EN: "The total notional cap is reached",
    },
    DenyCode.MAX_POSITION_NOTIONAL: {
        Language.FA: "ارزش این پوزیشن از سقف مجاز بیشتر است",
        Language.EN: "This position exceeds the per-position notional cap",
    },
    DenyCode.NO_ENTRIES: {
        Language.FA: "سیگنال هیچ قیمت ورودی ندارد",
        Language.EN: "The signal carries no entry price",
    },
    DenyCode.NO_MARKET_PRICE: {
        Language.FA: "قیمت لحظه‌ای از بروکر نرسید",
        Language.EN: "The broker did not return a live price",
    },
    DenyCode.INVALID_STOP: {
        Language.FA: "حد ضرر نامعتبر است (در سمت اشتباه یا برابر ورود)",
        Language.EN: "The stop-loss is invalid: wrong side of the entry, or equal to it",
    },
    DenyCode.TICK_VALUE_MISSING: {
        Language.FA: (
            "بروکر برای این نماد ارزش هر تیک را برنگردانده، پس ریسک لات قابل محاسبه نیست. "
            "نماد را در ترمینال به Market Watch اضافه کنید و دوباره همگام‌سازی کنید."
        ),
        Language.EN: (
            "The venue reported no tick value for this symbol, so a lot's risk cannot be "
            "measured. Add the symbol to the terminal's Market Watch and re-sync."
        ),
    },
    DenyCode.STOP_TOO_WIDE: {
        Language.FA: "فاصله‌ی حد ضرر از حد مجاز بیشتر است",
        Language.EN: "The stop is further away than the profile allows",
    },
    DenyCode.STOP_TOO_TIGHT: {
        Language.FA: "حد ضرر از یک تیک مقصد معامله نزدیک‌تر است",
        Language.EN: "The stop is closer than one venue tick",
    },
    DenyCode.TARGETS_INCONSISTENT: {
        Language.FA: "ترتیب اهداف سود با جهت معامله نمی‌خواند",
        Language.EN: "The take-profit ladder does not run in the trade's direction",
    },
    DenyCode.BELOW_MIN_NOTIONAL: {
        Language.FA: "حجم محاسبه‌شده از حداقل مجاز مقصد معامله کمتر است",
        Language.EN: "The computed size is below the venue minimum",
    },
    DenyCode.ABOVE_MAX_QTY: {
        Language.FA: "حجم محاسبه‌شده از سقف مجاز مقصد معامله بیشتر است",
        Language.EN: "The computed size is above the venue maximum",
    },
    DenyCode.RISK_EXCEEDED: {
        Language.FA: "ریسک این معامله از «سقف ریسک هر معامله» بیشتر است",
        Language.EN: 'This trade risks more than the "max risk per trade" setting',
    },
    DenyCode.INSUFFICIENT_MARGIN: {
        Language.FA: "مارجین آزاد کافی نیست",
        Language.EN: "There is not enough free margin",
    },
    DenyCode.LEVERAGE_TOO_HIGH: {
        Language.FA: "اهرم درخواستی از سقف مجاز بیشتر است",
        Language.EN: "The requested leverage is above the allowed maximum",
    },
    DenyCode.NO_BALANCE: {
        Language.FA: "موجودی حساب صفر است",
        Language.EN: "The account balance is zero",
    },
    DenyCode.GATE_ERROR: {
        Language.FA: "یکی از بررسی‌های ایمنی قابل ارزیابی نبود، پس معامله رد شد",
        Language.EN: "A safety check could not be evaluated, so the trade was denied",
    },
}


def label(code: DenyCode, language: Language = Language.FA) -> str:
    """The human sentence for a code. Falls back to the code itself.

    A missing label is a bug the test catches at build time, so the fallback is
    for the impossible case -- and it returns something showable rather than
    raising in front of the owner.
    """
    return LABELS.get(code, {}).get(language, code.value)


@dataclass(frozen=True, slots=True)
class Denial:
    """A refusal, with enough detail to act on.

    ``detail`` carries the numbers -- the limit that was hit, the value that hit
    it -- so the message can say "3 of 3 stop-losses today" rather than "daily
    limit reached". It is JSON-shaped because it is stored and rendered.
    """

    code: DenyCode
    detail: dict[str, Any] = field(default_factory=dict)

    def message(self, language: Language = Language.FA) -> str:
        return label(self.code, language)

    def __str__(self) -> str:
        if not self.detail:
            return self.code.value
        pairs = ", ".join(f"{key}={value}" for key, value in sorted(self.detail.items()))
        return f"{self.code.value} ({pairs})"


class TradeDeniedError(Exception):
    """Raised by the sizing pipeline when a trade cannot be built.

    Carries a :class:`Denial` rather than a string so the caller records the same
    code the gates would have, and the owner sees one vocabulary rather than two.
    """

    def __init__(self, code: DenyCode, **detail: Any) -> None:
        self.denial = Denial(code=code, detail=detail)
        super().__init__(str(self.denial))
