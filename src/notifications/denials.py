"""A refusal, explained with its own numbers, in the owner's language.

``deny.label`` names the rule that refused. That was all the owner ever saw,
with the numbers appended as raw ``key: value`` lines -- and the client's
question on 2026-09-16 was the direct result: "ریسک این معامله از سقف پروفایل
بیشتر است" above ``loss_usd: 10915.46 · risk_pct: 11.000 · limit_pct:
3.000000``, and nobody, Saeid included, could say what it meant.

What it meant: the channel's settings asked to risk 11% of the balance on each
trade, the ceiling on a single trade's risk was 3%, so every signal on that
channel was refused before it was sized. The sentence has to say that, name
both settings the way the settings screen names them, and say which one to
change.

One function per code that carries numbers worth reading. A code without an
entry here gets its label alone, which is right for the ones whose label
already says everything ("the kill switch is engaged").
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from src.domain.deny import DenyCode, label
from src.domain.enums import Language
from src.domain.symbols import broker_display
from src.notifications import format as fmt

Explainer = Callable[[Mapping[str, Any], Language], str | None]


def _n(value: Any, dp: int = 8) -> str:
    return fmt.number(value, max_dp=dp)


def _pct(value: Any) -> str:
    return fmt.number(value, max_dp=2)


def _risk_exceeded(d: Mapping[str, Any], lang: Language) -> str | None:
    if not {"risk_pct", "limit_pct", "loss_usd"} <= d.keys():
        return None
    if lang is Language.FA:
        return (
            f"اگر حد ضرر این معامله بخورد {_n(d['loss_usd'], 2)} دلار، یعنی "
            f"{_pct(d['risk_pct'])}٪ موجودی، از دست می‌رود؛ ولی «سقف ریسک هر معامله» "
            f"در تنظیمات {_pct(d['limit_pct'])}٪ است. «ریسک هر معامله» را کم کنید، "
            "یا اگر عمداً این‌قدر ریسک می‌خواهید، «سقف ریسک هر معامله» را بالا ببرید."
        )
    return (
        f"If this trade's stop is hit it loses {_n(d['loss_usd'], 2)} USD, "
        f'{_pct(d["risk_pct"])}% of the balance; the "max risk per trade" setting is '
        f'{_pct(d["limit_pct"])}%. Lower "risk per trade", or raise the ceiling if '
        "that much is intended."
    )


def _price_moved(d: Mapping[str, Any], lang: Language) -> str | None:
    why = d.get("why")
    market = _n(d.get("market"))
    fa = lang is Language.FA
    if why == "past_stop":
        return (
            f"قیمت بازار ({market}) از حد ضرر سیگنال ({_n(d.get('stop'))}) هم گذشته بود؛ "
            "ورود در این قیمت یعنی پوزیشنی که از همان ابتدا پشت حد ضررش است."
            if fa
            else f"The market ({market}) was already past the signal's stop ({_n(d.get('stop'))})."
        )
    if why == "past_target":
        return (
            f"قیمت بازار ({market}) به هدف اول سیگنال ({_n(d.get('target'))}) رسیده بود؛ "
            "سودی که سیگنال برایش بود دیگر در دسترس نیست."
            if fa
            else f"The market ({market}) had already reached the first target "
            f"({_n(d.get('target'))})."
        )
    if why == "all_targets_passed":
        return (
            f"قیمت بازار ({market}) از همه‌ی هدف‌های سیگنال گذشته بود؛ هدفی نمانده که "
            "برایش وارد شویم. اگر می‌خواهی چنین معامله‌ای فقط با حد ضرر باز شود، "
            "گزینه‌ی «ورود بدون هدف» را روشن کن."
            if fa
            else f"The market ({market}) is already past every target this signal offered; "
            'there is nothing left to aim at. Turn on "enter with no target" to take '
            "such trades stop-only."
        )
    if why == "drift":
        return (
            f"کانال ورود «مارکت» را روی {_n(d.get('written'))} داده بود و بازار الان "
            f"{market} است؛ {_pct(d.get('drift_pct'))}٪ بدتر، بیشتر از "
            f"{_pct(d.get('limit_pct'))}٪ مجاز. با این قیمت، فاصله‌ی حد ضرر و هدف "
            "دیگر همان معامله‌ی سیگنال نیست."
            if fa
            else f"The channel said market at {_n(d.get('written'))}; the market is now "
            f"{market}, {_pct(d.get('drift_pct'))}% worse, beyond the "
            f"{_pct(d.get('limit_pct'))}% allowed."
        )
    return None


def _position_open(d: Mapping[str, Any], lang: Language) -> str | None:
    symbol = d.get("symbol")
    if not symbol:
        return None
    side = d.get("side") or ""
    if lang is Language.FA:
        word = {"long": "خرید", "short": "فروش"}.get(str(side), str(side))
        return (
            f"روی {symbol} از قبل یک معامله‌ی {word} باز یا در انتظار است و روی هر "
            "نماد و جهت فقط یک معامله باز می‌شود."
        )
    return f"A {side} trade on {symbol} is already open or waiting; one per symbol and side."


def _stop_too_wide(d: Mapping[str, Any], lang: Language) -> str | None:
    if "distance_pct" not in d:
        return None
    if lang is Language.FA:
        return (
            f"حد ضرر {_pct(d['distance_pct'])}٪ با ورود فاصله دارد و «بیشترین فاصله‌ی حد ضرر» "
            f"در تنظیمات {_pct(d.get('limit_pct'))}٪ است."
        )
    return (
        f"The stop is {_pct(d['distance_pct'])}% from the entry; the limit is "
        f"{_pct(d.get('limit_pct'))}%."
    )


def _margin(d: Mapping[str, Any], lang: Language) -> str | None:
    if "required" not in d:
        return None
    if "free" in d:
        return (
            f"این معامله {_n(d['required'], 2)} دلار مارجین لازم دارد و فقط "
            f"{_n(d['free'], 2)} دلار آزاد است."
            if lang is Language.FA
            else f"The trade needs {_n(d['required'], 2)} USD of margin; "
            f"{_n(d['free'], 2)} is free."
        )
    if "allowed" in d:
        return (
            f"این معامله {_n(d['required'], 2)} دلار مارجین لازم دارد و سهم مجاز هر معامله "
            f"{_n(d['allowed'], 2)} دلار است."
            if lang is Language.FA
            else f"The trade needs {_n(d['required'], 2)} USD of margin; one trade may use "
            f"{_n(d['allowed'], 2)}."
        )
    return None


def _counted(fa: str, en: str, used: str, cap: str) -> Explainer:
    def explain(d: Mapping[str, Any], lang: Language) -> str | None:
        if used not in d or cap not in d:
            return None
        values = {"used": _n(d[used], 2), "cap": _n(d[cap], 2)}
        return (fa if lang is Language.FA else en).format(**values)

    return explain


def _unhealthy(d: Mapping[str, Any], lang: Language) -> str | None:
    return (
        "مقصد معامله به بررسی سلامت حساب درست جواب نداده بود؛ تا سالم شدن حساب سیگنالی روی آن "
        "اجرا نمی‌شود. وضعیت را در تنظیمات ← حساب‌ها ببینید."
        if lang is Language.FA
        else "The venue failed the account's health check; nothing trades on it until it "
        "recovers. See Settings → Accounts."
    )


def _unknown_symbol(d: Mapping[str, Any], lang: Language) -> str | None:
    symbol = d.get("symbol")
    if not symbol:
        return None
    # A canonical ccxt pair carries the internal settle suffix (`:USDT`) and
    # the exchange's slash. A broker reads the instrument as `XAUUSD` /
    # `WTIUSD`; the neutral sentence is true for both a broker and an exchange.
    display = broker_display(str(symbol))
    return (
        f"مقصد معامله، نماد {display} را ندارد."
        if lang is Language.FA
        else f"The venue does not list {display}."
    )


def _no_entries(d: Mapping[str, Any], lang: Language) -> str | None:
    return (
        "سیگنال نه قیمت ورود داشت و نه گفته بود با قیمت بازار وارد شوید."
        if lang is Language.FA
        else "The signal gave no entry price and did not say to enter at market."
    )


def _no_market_price(d: Mapping[str, Any], lang: Language) -> str | None:
    return (
        "بروکر برای این نماد قیمت لحظه‌ای برنگرداند، پس ورود با قیمت بازار قابل محاسبه نبود. ورود با قیمت نوشته‌شده در سیگنال هنوز ممکن است."
        if lang is Language.FA
        else "The broker returned no live price for this symbol, so a market entry could not be sized. An entry at the price written in the signal is still possible."
    )


def _below_min_notional(d: Mapping[str, Any], lang: Language) -> str | None:
    if not {"min_risk_usd", "risk_budget_usd", "minimum"} <= d.keys():
        return None
    if lang is Language.FA:
        return (
            f"کوچک‌ترین حجم مجاز بروکر ({_n(d['minimum'])} لات) با این حد ضرر حدود "
            f"{_n(d['min_risk_usd'], 2)} دلار ریسک دارد، اما بودجه‌ی ریسک این معامله "
            f"{_n(d['risk_budget_usd'], 2)} دلار است. با این موجودی، این نماد و این "
            "حد ضرر در هم نمی‌گنجند؛ موجودی را بیشتر کنید یا نمادی با حد ضرر نزدیک‌تر "
            "انتخاب کنید."
        )
    return (
        f"The broker's smallest order ({_n(d['minimum'])} lots) risks about "
        f"{_n(d['min_risk_usd'], 2)} USD at this stop, but this trade's risk budget is "
        f"{_n(d['risk_budget_usd'], 2)} USD. At this balance the symbol and stop do not "
        "fit; fund the account more, or choose a symbol with a closer stop."
    )


def _total_notional(d: Mapping[str, Any], lang: Language) -> str | None:
    if not {"open_usd", "adding_usd", "limit_usd"} <= d.keys():
        return None
    if lang is Language.FA:
        return (
            f"ارزش پوزیشن‌های باز {_n(d['open_usd'], 2)} دلار است، این معامله "
            f"{_n(d['adding_usd'], 2)} دلار اضافه می‌کند و «سقف کل پوزیشن» "
            f"{_n(d['limit_usd'], 2)} دلار است."
        )
    return (
        f"Open positions are worth {_n(d['open_usd'], 2)} USD; this trade adds "
        f"{_n(d['adding_usd'], 2)} USD and the total position cap is "
        f"{_n(d['limit_usd'], 2)} USD."
    )


EXPLAIN: dict[DenyCode, Explainer] = {
    DenyCode.RISK_EXCEEDED: _risk_exceeded,
    DenyCode.PRICE_MOVED: _price_moved,
    DenyCode.POSITION_ALREADY_OPEN: _position_open,
    DenyCode.STOP_TOO_WIDE: _stop_too_wide,
    DenyCode.INSUFFICIENT_MARGIN: _margin,
    DenyCode.ACCOUNT_UNHEALTHY: _unhealthy,
    DenyCode.UNKNOWN_SYMBOL: _unknown_symbol,
    DenyCode.NO_ENTRIES: _no_entries,
    DenyCode.NO_MARKET_PRICE: _no_market_price,
    DenyCode.BELOW_MIN_NOTIONAL: _below_min_notional,
    DenyCode.MAX_OPEN_POSITIONS: _counted(
        "{used} پوزیشن باز است و «سقف پوزیشن باز» {cap} است.",
        "{used} positions are open; the cap is {cap}.",
        "open",
        "limit",
    ),
    DenyCode.MAX_OPEN_PER_SYMBOL: _counted(
        "{used} پوزیشن روی این نماد باز است و «سقف پوزیشن هر نماد» {cap} است.",
        "{used} positions are open on this symbol; the per-symbol cap is {cap}.",
        "open",
        "limit",
    ),
    DenyCode.DAILY_SL_LIMIT: _counted(
        "امروز {used} بار حد ضرر خورده و «سقف حد ضرر روزانه» {cap} است؛ از فردا دوباره معامله می‌شود.",
        "{used} stops were hit today; the daily limit is {cap}. Trading resumes tomorrow.",
        "count",
        "limit",
    ),
    DenyCode.DAILY_LOSS_LIMIT: _counted(
        "نتیجه‌ی امروز {used} دلار است و «سقف زیان روزانه» {cap} دلار.",
        "Today's result is {used} USD; the daily loss limit is {cap}.",
        "pnl_usd",
        "limit_usd",
    ),
    DenyCode.MAX_TOTAL_NOTIONAL: _total_notional,
    DenyCode.MAX_POSITION_NOTIONAL: _counted(
        "ارزش این پوزیشن {used} دلار می‌شد و سقف هر پوزیشن {cap} دلار است.",
        "This position would be worth {used} USD; the per-position cap is {cap}.",
        "notional_usd",
        "limit_usd",
    ),
}


def explain(code: str | DenyCode | None, detail: Mapping[str, Any] | None, lang: Language) -> str:
    """The full sentence for a refusal: the rule, and what its numbers say."""
    if code is None:
        return ""
    try:
        deny_code = DenyCode(code)
    except ValueError:
        return str(code)
    explainer = EXPLAIN.get(deny_code)
    specific = explainer(detail or {}, lang) if explainer is not None else None
    return specific or label(deny_code, lang)


__all__ = ["EXPLAIN", "explain"]
