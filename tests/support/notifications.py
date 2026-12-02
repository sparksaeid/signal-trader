"""The payload each notification kind actually arrives with.

This is a *contract*, not a fixture. Every entry below was copied from the
producer that writes it -- the executor, the bracket manager, the watchdog, the
reconciler -- and the render tests replay them through the templates with
``StrictUndefined``, so a template that reaches for a key no producer writes
fails the build rather than showing an em dash on the owner's phone.

Four kinds have no producer yet. Their entries are the contract phase 8 and the
bot are expected to write, and having the template and the sample first means
the message is designed before the code that sends it.

``ALTERNATIVE_SHAPES`` exists because three kinds are written by more than one
place with genuinely different fields -- a close from the closer knows the
requested quantity, a close discovered by the reconciler knows the realized P&L,
and neither knows what the other does.
"""

from __future__ import annotations

from typing import Any

from src.domain.enums import NotificationKind

#: One representative payload per kind, keyed exactly as the producer writes it.
SAMPLE_PAYLOADS: dict[NotificationKind, dict[str, Any]] = {
    # src/ingestion -- not emitted yet; deliberate noise-avoidance.
    NotificationKind.SIGNAL_RECEIVED: {
        "channel": "Crypto Signals VIP",
        "symbol": "BTC/USDT:USDT",
        "side": "long",
        "entries": ["110000", "109500"],
        "targets": ["112000", "114000"],
        "stop": "108000.0",
    },
    # src/trading/executor.py::_announce_denial
    NotificationKind.SIGNAL_DENIED: {
        "trade_id": 41,
        "account": "bingx-demo",
        "symbol": "BTC/USDT:USDT",
        "side": "long",
        "reason": "daily_sl_limit",
        "message_fa": "سقف تعداد حد ضرر روزانه پر شده است",
        "details": {"limit": "3", "taken": "3"},
    },
    # src/parsing/worker.py::_notify_rejection and
    # src/trading/executor.py::_record_why_nothing_happened
    NotificationKind.SIGNAL_REJECTED: {
        "parsed_signal_id": 3016,
        "symbol": "DOGE/USDT:USDT",
        "side": "short",
        "code": "no_stop",
        "message_fa": "پیام حد ضرر نداشت و بدون حد ضرر معامله‌ای باز نمی‌شود",
        "message_en": "No stop price, and nothing is opened without one",
        "detail": None,
    },
    # src/trading/executor.py::_decide
    NotificationKind.ORDERS_REGISTERED: {
        "trade_id": 42,
        "account": "bingx-demo",
        "symbol": "BTC/USDT:USDT",
        "side": "long",
        "qty": "0.34940000000000000000",
        "entries": 1,
        "targets": 3,
        "stop": "108000.00000000000000000000",
        "risk_usd": "100.00000000",
        "warnings": ["rung 3 merged into rung 2: below the venue minimum"],
    },
    # src/trading/fills.py::refresh
    NotificationKind.POSITION_OPENED: {
        "trade_id": 42,
        "symbol": "BTC/USDT:USDT",
        "side": "long",
        "qty": "0.34940000000000000000",
        "avg_entry": "110012.30000000000000000000",
        "stop": "108000.00000000000000000000",
        "leverage": 5,
        "protected": True,
    },
    # src/trading/updates.py::_announce_target
    NotificationKind.TP_HIT: {
        "trade_id": 42,
        "symbol": "BTC/USDT:USDT",
        "side": "long",
        "tp_index": 1,
        "closed_qty": "0.17470000000000000000",
        "remaining_qty": "0.17470000000000000000",
    },
    # src/trading/updates.py::_announce_stop
    NotificationKind.SL_HIT: {
        "trade_id": 42,
        "symbol": "BTC/USDT:USDT",
        "side": "long",
        "stop_price": "110012.30000000000000000000",
        "initial_stop_price": "108000.00000000000000000000",
        "trailed": True,
        "closed_qty": "0.34940000000000000000",
        "remaining_qty": "0",
    },
    # src/trading/trailing.py::on_target_filled
    NotificationKind.TRAILING_MOVED: {
        "trade_id": 42,
        "symbol": "BTC/USDT:USDT",
        "side": "long",
        "tp_index": 1,
        "from": "108000.00000000000000000000",
        "to": "110012.30000000000000000000",
        "rule": "break_even_after_tp1",
    },
    # src/trading/updates.py::_announce_close
    NotificationKind.POSITION_CLOSED: {
        "trade_id": 42,
        "symbol": "BTC/USDT:USDT",
        "side": "long",
        "qty": "0.34940000000000000000",
        "avg_entry": "110012.30000000000000000000",
        "realized_pnl": "184.32000000",
        "fees": "3.85000000",
        "exit_reason": "trailing_sl",
    },
    # src/trading/closer.py::_expire_one
    NotificationKind.ENTRY_WITHDRAWN: {
        "trade_id": 42,
        "symbol": "ETH/USDT:USDT",
        "side": "long",
        "reason": "owner",
    },
    # src/trading/amend.py::SignalAmender._announce
    NotificationKind.SIGNAL_AMENDED: {
        "symbol": "BTW/USDT:USDT",
        "side": "long",
        "changes": [
            "#45: stop 0.71819 -> 0.72",
            "#45: targets 0.752, 0.78 -> 0.755, 0.79",
        ],
    },
    # src/trading/executor.py::_settle_after_entries
    NotificationKind.ORDER_FAILED: {
        "trade_id": 42,
        "symbol": "BTC/USDT:USDT",
        "side": "long",
        "reasons": ["entry 1: insufficient margin"],
    },
    # src/trading/watchdog.py::_escalate
    NotificationKind.PROTECTION_FAILED: {
        "trade_id": 42,
        "symbol": "BTC/USDT:USDT",
        "action": "emergency_close",
        "attempts": 3,
        "notes": ["stop rejected: -1013 price out of range"],
    },
    # Phase 8's health monitor.
    NotificationKind.ACCOUNT_UNHEALTHY: {
        "account": "bingx-live",
        "status": "unhealthy",
        "error": 'bingx {"code":100413,"msg":"Incorrect apiKey"}',
        "since": "2026-08-25T09:12:00+00:00",
    },
    # src/bot/handlers/commands.py and the supervisor's critical-failure path.
    NotificationKind.KILL_SWITCH: {
        "engaged": True,
        "reason": "critical task keeps failing: protection_watchdog",
        "by": "system",
    },
    # Phase 8's scheduler.
    NotificationKind.DAILY_SUMMARY: {
        "date": "2026-08-25",
        "trades": 6,
        "tp_count": 4,
        "sl_count": 2,
        "realized_pnl": "212.40000000",
        "fees": "11.20000000",
        "open_positions": 1,
    },
    # src/trading/reconciler.py::_adopt
    NotificationKind.SYSTEM_ERROR: {
        "kind": "adopted_position",
        "trade_id": 77,
        "symbol": "BTC/USDT:USDT",
        "side": "short",
        "contracts": "0.35000000000000000000",
    },
}

#: The other shapes a kind genuinely arrives in. Same template, different
#: producer, different keys -- which is exactly the case a single sample would
#: not catch.
ALTERNATIVE_SHAPES: tuple[tuple[str, NotificationKind, dict[str, Any]], ...] = (
    (
        "closer: a partial close, before the fill is known",
        NotificationKind.POSITION_CLOSED,
        {
            "trade_id": 42,
            "symbol": "BTC/USDT:USDT",
            "side": "long",
            "qty": "0.17470000000000000000",
            "remaining_qty": "0.17470000000000000000",
            "reason": "manual",
            "partial": True,
        },
    ),
    (
        "reconciler: a close nobody saw happen",
        NotificationKind.POSITION_CLOSED,
        {
            "trade_id": 42,
            "symbol": "BTC/USDT:USDT",
            "side": "long",
            "exit_reason": "reconciled",
            "realized_pnl": "-42.10000000",
            "reconciled": True,
        },
    ),
    (
        "expiry sweep: the signal's deadline passed before the entry filled",
        NotificationKind.ENTRY_WITHDRAWN,
        {"trade_id": 42, "symbol": "ETH/USDT:USDT", "side": "long", "reason": "expired"},
    ),
    (
        "bracket manager: some rungs failed but the stop is on",
        NotificationKind.ORDER_FAILED,
        {
            "trade_id": 42,
            "symbol": "BTC/USDT:USDT",
            "protected": True,
            "failed": ["tp2", "tp3"],
        },
    ),
    (
        "bracket manager: nothing protective could be placed",
        NotificationKind.PROTECTION_FAILED,
        {
            "trade_id": 42,
            "symbol": "BTC/USDT:USDT",
            "protected": False,
            "failed": ["sl"],
        },
    ),
    (
        "watchdog: the profile says alert rather than close",
        NotificationKind.PROTECTION_FAILED,
        {
            "trade_id": 42,
            "symbol": "BTC/USDT:USDT",
            "action": "alert_only",
            "attempts": 3,
            "notes": ["stop rejected three times"],
            "remaining_qty": "0.34940000000000000000",
        },
    ),
    (
        "the kill switch being released",
        NotificationKind.KILL_SWITCH,
        {"engaged": False},
    ),
    (
        "closer: the owner moved the stop to the entry from the Mini App",
        NotificationKind.TRAILING_MOVED,
        {
            "trade_id": 42,
            "symbol": "BTC/USDT:USDT",
            "side": "long",
            "from": "108000.00000000000000000000",
            "to": "110012.30000000000000000000",
            "manual": True,
            "break_even": True,
        },
    ),
    (
        "a trade the reconciler closed by mistake, reopened",
        NotificationKind.SYSTEM_ERROR,
        {
            "kind": "revived_position",
            "trade_id": 5,
            "symbol": "BTC/USDT:USDT",
            "side": "long",
            "contracts": "0.5232",
        },
    ),
    (
        "an error that is not an adopted position",
        NotificationKind.SYSTEM_ERROR,
        {"kind": "outbox_dead_letter", "detail": "3 notifications gave up"},
    ),
)


__all__ = ["ALTERNATIVE_SHAPES", "SAMPLE_PAYLOADS"]
