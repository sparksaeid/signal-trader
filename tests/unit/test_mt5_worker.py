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
