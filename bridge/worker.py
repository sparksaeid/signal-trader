"""Signal Trader MT5 worker.

Runs **inside the Wine prefix**, in the Windows Python that ships with it, and
executes the commands the core queues for one hosted account. It is not an EA and
does not run on the user's machine.

Environment (written by ``agent.py`` as a private JSON file):
  ST_CORE_URL, ST_BRIDGE_TOKEN, ST_LINK_ID, ST_CONFIG (path to JSON)
  ST_TERMINAL (terminal64.exe path), ST_MT5_LOGIN, ST_MT5_PASSWORD,
  ST_MT5_SERVER, ST_MT5_PORTABLE

The process exits non-zero when the terminal is unreachable; the agent restarts it
with backoff. The password file is deleted immediately after ``initialize``.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

# The embeddable Windows Python does not put the script's directory on
# sys.path (python311._pth controls it), so the vendored patch next to this
# file would otherwise be invisible and the IPC deadlock would remain.
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

WINE_PATCH = False
try:
    try:
        # Must be imported before MetaTrader5: it hooks the extension's
        # ReadFile so the Wine IPC handshake can leave STATUS_INITIALIZING.
        import wine_mt5_patch  # noqa: F401

        WINE_PATCH = True
    except Exception as exc:  # pragma: no cover - native Windows or an old prefix
        print(f"wine ipc patch unavailable: {exc}", file=sys.stderr)
    import MetaTrader5 as mt5
except Exception as exc:  # pragma: no cover - only on a misconfigured prefix
    print(f"MetaTrader5 package is not available: {exc}", file=sys.stderr)
    raise SystemExit(2) from exc

POLL_SECONDS = 25
HEARTBEAT_SECONDS = 30
JOURNAL_TTL_SECONDS = 86_400
SUCCESS_CODES = {10008, 10009}  # PLACED, DONE


def _config() -> dict[str, Any]:
    path = os.environ["ST_CONFIG"]
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    os.remove(path)
    return data


class Client:
    def __init__(self, base: str, token: str, link_id: int) -> None:
        self.base = base.rstrip("/")
        self.token = token
        self.link_id = link_id

    def _request(self, method: str, path: str, body: dict | None = None) -> dict:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(
            f"{self.base}{path}",
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(request, timeout=POLL_SECONDS + 15) as response:
            raw = response.read()
        return json.loads(raw) if raw else {}

    def commands(self) -> list[dict]:
        query = urllib.parse.urlencode({"link_id": self.link_id, "wait": POLL_SECONDS})
        return list(self._request("GET", f"/bridge/v1/commands?{query}").get("commands") or [])

    def result(self, payload: dict) -> None:
        self._request("POST", "/bridge/v1/results", payload)

    def heartbeat(self, payload: dict) -> None:
        self._request("POST", "/bridge/v1/heartbeat", payload)

    def status(self, value: str, error: str | None = None) -> None:
        body: dict[str, Any] = {"status": value}
        if error:
            body["error"] = error[:2000]
        self._request("POST", f"/bridge/v1/accounts/{self.link_id}/status", body)


class Journal:
    def __init__(self, path: str) -> None:
        self.path = path
        self.items: dict[str, dict] = {}
        if os.path.isfile(path):
            try:
                with open(path, encoding="utf-8") as handle:
                    self.items = json.load(handle)
            except Exception:
                self.items = {}

    def get(self, command_id: str) -> dict | None:
        return self.items.get(command_id)

    def put(self, command_id: str, payload: dict) -> None:
        self.items[command_id] = {"at": int(time.time()), "payload": payload}
        self._prune()
        tmp = f"{self.path}.tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(self.items, handle)
        os.replace(tmp, self.path)

    def _prune(self) -> None:
        cutoff = int(time.time()) - JOURNAL_TTL_SECONDS
        self.items = {
            key: value for key, value in self.items.items() if value.get("at", 0) >= cutoff
        }


def _terminal_connected() -> bool:
    info = mt5.terminal_info()
    return bool(getattr(info, "connected", False)) if info is not None else False


def _initialize(config: dict) -> None:
    terminal = config.get("terminal")
    login = int(config["login"])
    server = config["server"]

    def matches() -> bool:
        if not _terminal_connected():
            return False
        info = mt5.account_info()
        return info is not None and info.login == login and info.server == server

    # First attach to a terminal the agent already started; a saved account
    # there logs itself in. Only a fresh prefix needs the credentials. The
    # terminal can keep a cached account_info after a restart while its network
    # session is dead (account 111344 did on 2026-12-15: login/server matched,
    # connected was false, no ticks arrived and the worker still reported the
    # link connected because terminal_info() was not None). Require a live
    # connection and fall through to the credential login when it is absent.
    ok = mt5.initialize(terminal, portable=True, timeout=60_000) if terminal else mt5.initialize()
    if ok:
        deadline = time.time() + 45.0
        while time.time() < deadline and not matches():
            time.sleep(1.0)
    if not ok or not matches():
        if ok:
            mt5.shutdown()
        ok = (
            mt5.initialize(
                terminal,
                login=login,
                password=config["password"],
                server=server,
                portable=True,
                timeout=60_000,
            )
            if terminal
            else mt5.initialize(
                login=login, password=config["password"], server=server, timeout=60_000
            )
        )
        if not ok:
            raise SystemExit(f"mt5.initialize failed: {mt5.last_error()}")
        deadline = time.time() + 120.0
        while time.time() < deadline and not matches():
            time.sleep(2.0)
        if not matches():
            mt5.shutdown()
            raise SystemExit("MT5 did not log in to the broker")
    account = mt5.account_info()


def _retcode(result: Any) -> int | None:
    return getattr(result, "retcode", None) if result is not None else None


def _as_dict(result: Any) -> dict:
    if result is None:
        return {}
    if hasattr(result, "_asdict"):
        return dict(result._asdict())
    return {
        name: getattr(result, name)
        for name in ("retcode", "order", "deal", "volume", "price", "comment", "request_id")
        if hasattr(result, name)
    }


def _symbol(symbol: str) -> Any:
    # Select before reading info. A symbol outside Market Watch can have no
    # symbol_info until it is selected; checking info first returned None and
    # skipped symbol_select entirely, so the feed never started. The live
    # account 111344 streamed gold while EURUSD/GBPUSD/USDCAD/GBPNZD stayed
    # silent. Select unconditionally too: visible in the broker list is not
    # the same as subscribed to a feed.
    mt5.symbol_select(symbol, True)
    info = mt5.symbol_info(symbol)
    if info is None:
        return None
    if not getattr(info, "visible", True):
        mt5.symbol_select(symbol, True)
        info = mt5.symbol_info(symbol) or info
    return info


def _tick(symbol: str, *, attempts: int = 30, delay: float = 0.5) -> Any:
    """A quote with a real price, not the zero a just-selected symbol returns.

    ``symbol_select`` makes a symbol visible, but the first ``symbol_info_tick``
    after it is often ``(0, 0, 0)`` until the terminal's subscription starts.
    Reading that as a price is how a gold signal was denied as "no entry price"
    at 15:19 on 2026-12-07: the tick existed, all three fields were zero, and
    the planner refused the market entry. Wait for a positive quote; return
    ``None`` if the venue never produces one.

    Fifteen seconds (30 * 0.5), not five: a live symbol that was not in Market
    Watch can take longer than five seconds to receive its first quote, and the
    bridge ping timeout is 30 seconds. The 2026-12-14 USDCAD/GBPNZD signals
    exhausted the old five-second wait and were reported as no price.

    Re-select periodically during the wait: one ``symbol_select`` while the
    terminal is still settling can be ignored, and a symbol that never entered
    Market Watch then waits out the whole window without a chance to recover.
    """
    if not _terminal_connected() or _symbol(symbol) is None:
        return None
    for attempt in range(max(1, attempts)):
        tick = mt5.symbol_info_tick(symbol)
        if tick is not None and (tick.bid > 0 or tick.ask > 0 or tick.last > 0):
            return tick
        if attempt and attempt % 10 == 0:
            mt5.symbol_select(symbol, True)
        time.sleep(delay)
    return None


def _ping_diagnostic(symbol: str) -> dict[str, Any]:
    """Why a ping produced no price, in terms the core can keep in a denial."""
    connected = _terminal_connected()
    info = mt5.symbol_info(symbol)
    if not connected:
        reason = "terminal_disconnected"
    elif info is None:
        reason = "symbol_missing"
    else:
        try:
            trade_mode = int(getattr(info, "trade_mode", 4))
        except (TypeError, ValueError):
            trade_mode = 4
        if trade_mode in (0, 3):
            reason = "symbol_disabled"
        elif not bool(getattr(info, "visible", True)):
            reason = "not_selected"
        else:
            reason = "no_quote"
    return {
        "symbol": symbol,
        "reason": reason,
        "visible": bool(getattr(info, "visible", False)) if info is not None else False,
        "trade_mode": int(getattr(info, "trade_mode", 0) or 0) if info is not None else None,
        "terminal_connected": connected,
    }


def _order_send(request: dict) -> Any:
    result = mt5.order_send(request)
    if _retcode(result) == 10030:
        for mode_name in ("ORDER_FILLING_FOK", "ORDER_FILLING_IOC", "ORDER_FILLING_RETURN"):
            mode = getattr(mt5, mode_name, None)
            if mode is None:
                continue
            attempt = dict(request)
            attempt["type_filling"] = int(mode)
            candidate = mt5.order_send(attempt)
            if _retcode(candidate) != 10030:
                return candidate
    return result


def execute(command: dict) -> dict:
    kind = str(command.get("kind", "")).lower()
    payload = command.get("payload") or {}
    if kind == "ping":
        price = None
        tick_value = None
        tried: list[str] = []
        for symbol in payload.get("symbols") or []:
            name = str(symbol)
            tried.append(name)
            tick = _tick(name)
            if tick is not None:
                price = str(tick.ask or tick.bid or tick.last)
                info = mt5.symbol_info(name)
                if info is not None and info.trade_tick_value:
                    tick_value = str(info.trade_tick_value)
                break
        if price is None:
            diagnostic = _ping_diagnostic(tried[-1]) if tried else None
            return {
                "status": "OK",
                "price": price,
                "tick_value": tick_value,
                "retcode": None,
                "message": diagnostic["reason"] if diagnostic else None,
                "result": diagnostic,
            }
        return {"status": "OK", "price": price, "tick_value": tick_value, "retcode": None}

    if kind == "sync_account":
        account = mt5.account_info()
        result = {
            "status": "OK",
            "account": _account(account),
            "orders": _orders(),
            "positions": _positions(),
        }
        # Deal history is only needed when the reconciler prices a close; asking
        # on every heartbeat would carry 24 hours of executions each time.
        if payload.get("deals"):
            result["deals"] = _deals(payload)
        return result

    if kind == "sync_symbols":
        return {"status": "OK", "symbols": _symbols()}

    if kind == "open":
        return _open(payload)
    if kind == "modify":
        return _modify(payload)
    if kind == "close":
        return _close(payload)
    if kind == "cancel":
        return _cancel(payload)
    return {"status": "REJECTED", "message": f"unknown command kind {kind!r}"}


def _open(payload: dict) -> dict:
    symbol = str(payload["symbol"])
    info = _symbol(symbol)
    tick = _tick(symbol)
    if info is None or tick is None:
        return {"status": "REJECTED", "message": "symbol_or_tick_unavailable"}
    side = str(payload["side"]).upper()
    volume = float(payload["volume"])
    order_type = str(payload.get("order_type") or "MARKET").upper()
    digits = int(getattr(info, "digits", 5))

    def price(value: Any) -> float | None:
        return None if value in (None, "") else round(float(value), digits)

    if order_type == "MARKET":
        action = mt5.TRADE_ACTION_DEAL
        market = float(tick.ask if side == "BUY" else tick.bid)
        kind = mt5.ORDER_TYPE_BUY if side == "BUY" else mt5.ORDER_TYPE_SELL
        price_used = market
    else:
        action = mt5.TRADE_ACTION_PENDING
        wanted = price(payload.get("price") or payload.get("trigger_price"))
        if wanted is None:
            return {"status": "REJECTED", "message": "pending_order_requires_price"}
        market = float(tick.ask if side == "BUY" else tick.bid)
        if side == "BUY":
            kind = mt5.ORDER_TYPE_BUY_LIMIT if wanted < market else mt5.ORDER_TYPE_BUY_STOP
        else:
            kind = mt5.ORDER_TYPE_SELL_LIMIT if wanted > market else mt5.ORDER_TYPE_SELL_STOP
        price_used = wanted

    request = {
        "action": action,
        "symbol": symbol,
        "type": kind,
        "volume": volume,
        "price": price_used,
        "sl": price(payload.get("sl")) or 0.0,
        "tp": price(payload.get("tp")) or 0.0,
        "deviation": int(payload.get("deviation") or 20),
        "magic": int(payload.get("magic") or 0),
        "comment": str(payload.get("comment") or "")[:31],
    }
    expiration = payload.get("expiration")
    if action == mt5.TRADE_ACTION_PENDING and expiration:
        request["type_time"] = mt5.ORDER_TIME_SPECIFIED
        request["expiration"] = int(expiration)
    result = _order_send(request)
    raw = _as_dict(result)
    if _retcode(result) not in SUCCESS_CODES:
        return {
            "status": "REJECTED",
            "retcode": _retcode(result),
            "message": getattr(result, "comment", "rejected"),
            "result": raw,
        }
    ticket = raw.get("order") or raw.get("deal") or raw.get("ticket")
    filled = raw.get("volume") or volume
    return {
        "status": "OK",
        "retcode": _retcode(result),
        "ticket": ticket,
        "order": raw.get("order"),
        "filled_volume": str(filled),
        "price": str(raw.get("price") or price_used),
        "sl": str(payload.get("sl") or ""),
        "tp": str(payload.get("tp") or ""),
        "message": getattr(result, "comment", "done"),
    }


def _modify(payload: dict) -> dict:
    ticket = int(payload["ticket"])
    request = {
        "action": mt5.TRADE_ACTION_SLTP,
        "position": ticket,
        "sl": float(payload.get("sl") or 0),
        "tp": float(payload.get("tp") or 0),
    }
    result = _order_send(request)
    raw = _as_dict(result)
    if _retcode(result) not in SUCCESS_CODES:
        return {"status": "REJECTED", "retcode": _retcode(result), "result": raw}
    return {"status": "OK", "retcode": _retcode(result), "ticket": ticket, "result": raw}


def _close(payload: dict) -> dict:
    ticket = int(payload["ticket"])
    positions = mt5.positions_get(ticket=ticket) or ()
    if not positions:
        return {"status": "REJECTED", "message": "position_not_found", "ticket": ticket}
    position = positions[0]
    info = _symbol(position.symbol)
    tick = _tick(position.symbol)
    if info is None or tick is None:
        return {"status": "REJECTED", "message": "symbol_or_tick_unavailable"}
    volume = float(payload.get("volume") or 0) or float(position.volume)
    if volume > float(position.volume):
        return {"status": "REJECTED", "message": "close_volume_exceeds_position"}
    closing_buy = position.type == mt5.POSITION_TYPE_SELL
    request = {
        "action": mt5.TRADE_ACTION_DEAL,
        "position": ticket,
        "symbol": position.symbol,
        "volume": volume,
        "type": mt5.ORDER_TYPE_BUY if closing_buy else mt5.ORDER_TYPE_SELL,
        "price": float(tick.ask if closing_buy else tick.bid),
        "deviation": 20,
        "magic": int(position.magic or 0),
        "comment": str(payload.get("client_order_id") or "")[:31],
    }
    result = _order_send(request)
    raw = _as_dict(result)
    if _retcode(result) not in SUCCESS_CODES:
        return {"status": "REJECTED", "retcode": _retcode(result), "result": raw}
    return {
        "status": "OK",
        "retcode": _retcode(result),
        "ticket": ticket,
        "filled_volume": str(raw.get("volume") or volume),
        "price": str(raw.get("price") or request["price"]),
        "result": raw,
    }


def _cancel(payload: dict) -> dict:
    ticket = int(payload["ticket"])
    result = mt5.order_send({"action": mt5.TRADE_ACTION_REMOVE, "order": ticket})
    raw = _as_dict(result)
    if _retcode(result) not in SUCCESS_CODES:
        return {"status": "REJECTED", "retcode": _retcode(result), "result": raw}
    return {"status": "OK", "retcode": _retcode(result), "ticket": ticket, "result": raw}


def _account(account: Any) -> dict:
    if account is None:
        return {}
    return {
        "balance": str(account.balance),
        "equity": str(account.equity),
        "margin_free": str(account.margin_free),
        "margin_used": str(account.margin),
        "leverage": int(account.leverage),
        "currency": account.currency,
    }


def _symbols() -> list[dict]:
    """Every symbol the terminal reports, with the specs sizing needs.

    The broker's names carry suffixes (``EURUSD.``, ``WTIUSD.``) and some
    instruments have broker-specific names (``WTIUSD`` for the signal's
    ``USOIL``). Filtering this list against a canonical allow-list dropped
    every one of them and persisted an empty snapshot, which made a connected
    account unable to resolve any signal. The adapter resolves canonical names
    against the broker's list; the list itself must be the broker's, unfiltered.
    """
    out: list[dict] = []
    for info in mt5.symbols_get() or ():
        out.append(
            {
                "symbol": info.name,
                "digits": int(info.digits),
                "point": str(info.point),
                "tick_size": str(info.trade_tick_size or info.point),
                "tick_value": str(info.trade_tick_value),
                "contract_size": str(info.trade_contract_size),
                "volume_min": str(info.volume_min),
                "volume_step": str(info.volume_step),
                "volume_max": str(info.volume_max),
                "stops_level": int(info.trade_stops_level),
                # 0 disabled, 1 long-only, 2 short-only, 3 close-only, 4 full.
                # The live account can list a symbol that it does not let this
                # account trade; that must not reach a price request.
                "trade_mode": int(info.trade_mode),
            }
        )
    return out


def _positions() -> list[dict]:
    out: list[dict] = []
    for item in mt5.positions_get() or ():
        out.append(
            {
                "ticket": int(item.ticket),
                "symbol": item.symbol,
                "type": "BUY" if item.type == mt5.POSITION_TYPE_BUY else "SELL",
                "volume": str(item.volume),
                "price_open": str(item.price_open),
                "price_current": str(item.price_current),
                "sl": str(item.sl),
                "tp": str(item.tp),
                "profit": str(item.profit),
                "magic": int(item.magic or 0),
                "comment": item.comment,
            }
        )
    return out


def _deals(payload: dict) -> list[dict]:
    """Recent executions, including the ones the broker made for us.

    A take-profit or stop attached to the position executes with no order row in
    this system. Its deal is the only record of the price, profit, fee and why
    it closed; without it the reconciler booked the close as `reconciled` with a
    zero P&L.

    **The range end is deliberately far in the future.** MT5's history is
    stamped in the broker's server time, which runs ahead of UTC; asking for
    ``now + 60`` silently hid every deal of the last hour (trade 41's target hit
    was reported as a reconciled close with a zero P&L for exactly this reason).
    Asking to ``now + 2 days`` covers any server offset we have seen.
    """
    now = int(time.time())
    start = int(payload.get("deals_since") or (now - 7 * 86_400))
    rows = mt5.history_deals_get(start, now + 2 * 86_400) or ()
    out: list[dict] = []
    for deal in rows:
        out.append(
            {
                "ticket": int(deal.ticket),
                "order": int(deal.order),
                "position": int(getattr(deal, "position_id", 0) or 0),
                "symbol": str(deal.symbol or ""),
                "type": "BUY" if int(deal.type) == 0 else "SELL",
                "entry": int(getattr(deal, "entry", 0) or 0),
                "volume": str(deal.volume),
                "price": str(deal.price),
                "profit": str(deal.profit),
                "commission": str(getattr(deal, "commission", 0) or 0),
                "swap": str(getattr(deal, "swap", 0) or 0),
                "fee": str(getattr(deal, "fee", 0) or 0),
                # MT5: 4 = stop-loss, 5 = take-profit, others are client/venue.
                "reason": int(getattr(deal, "reason", 0) or 0),
                "comment": str(getattr(deal, "comment", "") or ""),
                "time": int(deal.time),
            }
        )
    # A busy account can close hundreds of positions in a week. The newest two
    # thousand still covers every trade the reconciler can be pricing, and the
    # core filters by position ticket anyway.
    return sorted(out, key=lambda row: row["time"])[-2000:]


def _orders() -> list[dict]:
    """Resting orders, for the core's cancel/verify path.

    A pending order's ticket is not a position ticket; the closer has to see it
    before it can safely cancel it. The result is also what makes
    ``fetch_order`` truthful for MT5 instead of "not tracked".
    """
    buy_types = {
        mt5.ORDER_TYPE_BUY_LIMIT,
        mt5.ORDER_TYPE_BUY_STOP,
        mt5.ORDER_TYPE_BUY_STOP_LIMIT,
    }
    out: list[dict] = []
    for item in mt5.orders_get() or ():
        side = "BUY" if item.type in buy_types else "SELL"
        if item.type in (mt5.ORDER_TYPE_BUY_LIMIT, mt5.ORDER_TYPE_SELL_LIMIT):
            order_type = "LIMIT"
        elif item.type in (mt5.ORDER_TYPE_BUY_STOP, mt5.ORDER_TYPE_SELL_STOP):
            order_type = "STOP"
        else:
            order_type = "STOP_LIMIT"
        out.append(
            {
                "ticket": int(item.ticket),
                "symbol": item.symbol,
                "type": side,
                "order_type": order_type,
                "volume": str(item.volume_current),
                "price_open": str(item.price_open),
                "sl": str(item.sl),
                "tp": str(item.tp),
                "state": int(item.state),
                "comment": item.comment,
            }
        )
    return out


def _heartbeat(client: Client, link_id: int) -> None:
    client.heartbeat(
        {
            "link_id": link_id,
            "terminal_connected": _terminal_connected(),
            "account": _account(mt5.account_info()),
            "positions": _positions(),
            "server_time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
    )


def main() -> int:
    config = _config()
    base = os.environ.get("ST_CORE_URL") or config["core_url"]
    token = os.environ.get("ST_BRIDGE_TOKEN") or config["bridge_token"]
    link_id = int(config["link_id"])
    client = Client(base, token, link_id)
    try:
        _initialize(config)
    except (SystemExit, Exception) as exc:
        # The agent only sees the exit code, and the owner's add-account
        # request only sees "did not log in" -- the broker's reason (wrong
        # password, unknown server, IPC timeout) lived in this log alone.
        # Report it while the config (and the core credentials) still exist.
        reason = str(exc) or type(exc).__name__
        password = str(config.get("password") or "")
        if password:
            reason = reason.replace(password, "***")
        print(f"mt5 login failed: {reason}", file=sys.stderr)
        try:
            client.status("DEGRADED", reason)
        except Exception as report_exc:
            print(f"core unreachable while reporting login failure: {report_exc}", file=sys.stderr)
        raise
    journal = Journal(os.path.join(os.path.dirname(os.environ["ST_CONFIG"]), "executed.json"))

    last_heartbeat = 0.0
    while True:
        try:
            if time.time() - last_heartbeat >= HEARTBEAT_SECONDS:
                _heartbeat(client, link_id)
                last_heartbeat = time.time()
            for command in client.commands():
                command_id = str(command["id"])
                previous = journal.get(command_id)
                if previous is not None:
                    client.result(previous)
                    continue
                try:
                    result = execute(command)
                except Exception as exc:  # never let one bad command kill the worker
                    result = {"status": "ERROR", "message": f"{type(exc).__name__}: {exc}"}
                payload = {"id": command_id, **result}
                journal.put(command_id, payload)
                client.result(payload)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            print(f"core unreachable: {exc}", file=sys.stderr)
            time.sleep(2)
        except Exception as exc:
            print(f"worker loop error: {type(exc).__name__}: {exc}", file=sys.stderr)
            time.sleep(2)


if __name__ == "__main__":
    raise SystemExit(main())
