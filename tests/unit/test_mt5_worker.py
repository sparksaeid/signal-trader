"""The hosted MT5 worker must select a symbol before asking the terminal for it.

A live account streamed XAUUSD while EURUSD, GBPUSD, USDCAD and GBPNZD returned no
price. ``symbol_info`` can be empty for a symbol that is not in Market Watch; the
old order read info first and returned before ``symbol_select`` ran. The worker
also reports why a ping had no quote instead of only a null price.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest


class _FakeMT5:
    def __init__(self, symbols: dict[str, dict[str, Any]]) -> None:
        self.symbols = symbols
        self.selected: set[str] = set()

    def symbol_select(self, name: str, select: bool) -> bool:
        if name not in self.symbols:
            return False
        if select:
            self.selected.add(name)
        else:
            self.selected.discard(name)
        return True

    def symbol_info(self, name: str) -> Any:
        if name not in self.symbols or name not in self.selected:
            return None
        row = self.symbols[name]
        return SimpleNamespace(
            name=name,
            visible=row.get("visible", True),
            trade_mode=row.get("trade_mode", 4),
            trade_tick_value=row.get("tick_value", 1.0),
        )

    def symbol_info_tick(self, name: str) -> Any:
        if name not in self.selected:
            return None
        row = self.symbols[name]
        if not row.get("quoted", True):
            return SimpleNamespace(bid=0.0, ask=0.0, last=0.0)
        return SimpleNamespace(bid=1.08, ask=1.0801, last=0.0)

    def terminal_info(self) -> Any:
        return SimpleNamespace(connected=True)


def _load_worker(monkeypatch: pytest.MonkeyPatch, fake: _FakeMT5) -> Any:
    module = types.ModuleType("MetaTrader5")
    module.symbol_select = fake.symbol_select  # type: ignore[attr-defined]
    module.symbol_info = fake.symbol_info  # type: ignore[attr-defined]
    module.symbol_info_tick = fake.symbol_info_tick  # type: ignore[attr-defined]
    module.terminal_info = fake.terminal_info  # type: ignore[attr-defined]
    for name in ("initialize", "shutdown", "account_info", "last_error"):
        value = getattr(fake, name, None)
        if value is not None:
            setattr(module, name, value)
    monkeypatch.setitem(sys.modules, "MetaTrader5", module)
    monkeypatch.setitem(sys.modules, "wine_mt5_patch", types.ModuleType("wine_mt5_patch"))
    path = Path(__file__).resolve().parents[2] / "bridge" / "worker.py"
    spec = importlib.util.spec_from_file_location("sst_bridge_worker_under_test", path)
    assert spec is not None and spec.loader is not None
    worker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(worker)
    monkeypatch.setattr(worker.time, "sleep", lambda _seconds: None)
    return worker


def test_a_symbol_outside_market_watch_is_selected_before_reading_info(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeMT5({"EURUSD.": {}})
    worker = _load_worker(monkeypatch, fake)

    assert worker._symbol("EURUSD.") is not None
    assert fake.selected == {"EURUSD."}
    tick = worker._tick("EURUSD.", attempts=2, delay=0)
    assert tick is not None
    assert tick.bid == 1.08


def test_ping_selects_the_symbol_and_returns_its_live_price(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeMT5({"GBPUSD.": {}})
    worker = _load_worker(monkeypatch, fake)

    result = worker.execute({"kind": "ping", "payload": {"symbols": ["GBPUSD."]}})

    assert result["status"] == "OK"
    assert result["price"] == "1.0801"
    assert result["tick_value"] == "1.0"
    assert fake.selected == {"GBPUSD."}


def test_a_ping_without_a_tick_says_why(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeMT5({"USDCAD.": {"quoted": False}})
    worker = _load_worker(monkeypatch, fake)

    result = worker.execute({"kind": "ping", "payload": {"symbols": ["USDCAD."]}})

    assert result["status"] == "OK"
    assert result["price"] is None
    assert result["message"] == "no_quote"
    assert result["result"]["symbol"] == "USDCAD."
    assert result["result"]["reason"] == "no_quote"
    assert result["result"]["trade_mode"] == 4


def test_a_ping_for_a_missing_symbol_reports_it_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeMT5({})
    worker = _load_worker(monkeypatch, fake)

    result = worker.execute({"kind": "ping", "payload": {"symbols": ["EURUSD."]}})

    assert result["price"] is None
    assert result["message"] == "symbol_missing"
    assert result["result"]["reason"] == "symbol_missing"


def test_a_cached_account_on_a_dead_terminal_is_not_attached_without_login(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Account 111344 matched login/server from cache while connected was false.

    The worker skipped the credential login, reported the link connected, and
    served a stale gold price while EURUSD/GBPUSD never got a tick.
    """

    class _AuthMT5(_FakeMT5):
        def __init__(self) -> None:
            super().__init__({})
            self.connected = False
            self.initialize_calls: list[dict[str, Any]] = []

        def initialize(self, *_args: Any, **kwargs: Any) -> bool:
            self.initialize_calls.append(kwargs)
            if kwargs.get("login"):
                self.connected = True
            return True

        def shutdown(self) -> None:
            self.connected = False
            self.initialize_calls.append({"shutdown": True})

        def terminal_info(self) -> Any:
            return SimpleNamespace(connected=self.connected)

        def account_info(self) -> Any:
            return SimpleNamespace(login=111344, server="AronMarkets-MT5")

    fake = _AuthMT5()
    worker = _load_worker(monkeypatch, fake)
    ticks = iter(range(0, 1000, 10))
    monkeypatch.setattr(worker.time, "time", lambda: next(ticks))
    worker._initialize(
        {
            "login": 111344,
            "password": "secret",
            "server": "AronMarkets-MT5",
            "portable": True,
            "terminal": None,
        }
    )

    assert fake.connected is True
    assert any(call.get("login") == 111344 for call in fake.initialize_calls)
    assert any(call.get("shutdown") for call in fake.initialize_calls)


def test_a_disconnected_terminal_reports_itself_in_a_ping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _OfflineMT5(_FakeMT5):
        def terminal_info(self) -> Any:
            return SimpleNamespace(connected=False)

    fake = _OfflineMT5({"EURUSD.": {}})
    worker = _load_worker(monkeypatch, fake)

    result = worker.execute({"kind": "ping", "payload": {"symbols": ["EURUSD."]}})

    assert result["price"] is None
    assert result["message"] == "terminal_disconnected"
    assert result["result"]["terminal_connected"] is False
