"""Report what each venue can actually do, straight from the installed ccxt.

Read-only: no keys, no network, no orders. It reads ccxt's own capability
declarations, which is the difference between "the exchange's marketing page says
it supports TP/SL" and "the library we are going to call can place one".

    uv run python scripts/exchange_capabilities.py

Re-run it after every ccxt upgrade. The answer moves: this project's Toobit
decision was originally taken from a summary of ccxt's git master and turned out
to disagree with the released version on four separate flags.
"""

from __future__ import annotations

import sys

import ccxt
import ccxt.pro

VENUES = ("bingx", "toobit")

#: Everything the execution layer needs from a venue, and why.
REQUIREMENTS: list[tuple[str, str, bool]] = [
    # (capability, what it is used for, is it a hard requirement)
    ("swap", "USDT-M perpetuals at all", True),
    ("createOrder", "place an entry", True),
    ("createOrderWithTakeProfitAndStopLoss", "attach the stop to the entry", False),
    ("createStopOrder", "place a stop as a separate order", False),
    ("createTriggerOrder", "place the take-profit ladder", False),
    ("createOrders", "place the whole ladder in one round trip", False),
    ("cancelOrder", "cancel a resting entry", True),
    ("cancelAllOrders", "flatten on kill switch", False),
    ("setLeverage", "apply the profile's leverage", False),
    ("setMarginMode", "force isolated margin", False),
    ("setPositionMode", "match the account's one-way / hedge setting", False),
    ("fetchPositions", "reconcile against the venue", False),
    ("fetchOpenOrders", "reconcile resting orders", True),
    ("fetchMyTrades", "recover fills and realised PnL", True),
]

WS_REQUIREMENTS = ["watchOrders", "watchMyTrades", "watchBalance", "watchPositions"]

#: Without at least one of these, the venue cannot hold a stop-loss itself --
#: and the client has declined a stop that lives in our process (ADR-004).
STOP_CAPABILITIES = (
    "createOrderWithTakeProfitAndStopLoss",
    "createStopOrder",
    "createTriggerOrder",
)


def flag(value: object) -> str:
    if value is True:
        return "yes"
    if value in (False, None):
        return "NO"
    return str(value)


def report(venue: str) -> bool:
    """Print one venue's capabilities. Returns whether it can hold its own stop."""
    rest = getattr(ccxt, venue)()
    has = rest.describe()["has"]
    urls = rest.describe()["urls"]

    print(f"\n{'=' * 66}\n{venue.upper()}\n{'=' * 66}")

    demo = urls.get("test")
    print(f"  demo / testnet : {'yes -> ' + str(demo.get('swap', demo)) if demo else 'NO'}")
    print()

    for name, purpose, required in REQUIREMENTS:
        mark = flag(has.get(name))
        tag = "  (required)" if required and mark == "NO" else ""
        print(f"  {name:38} {mark:5} {purpose}{tag}")

    print()
    try:
        ws = getattr(ccxt.pro, venue)().describe()["has"]
        for name in WS_REQUIREMENTS:
            print(f"  {name:38} {flag(ws.get(name)):5} websocket")
    except AttributeError:
        print("  (no websocket support in ccxt.pro)")

    can_stop = any(has.get(c) is True for c in STOP_CAPABILITIES)
    print()
    if can_stop:
        print("  VERDICT: the venue can hold the stop-loss itself.")
    else:
        print("  VERDICT: ccxt cannot place ANY stop order on this venue.")
        print("           Per ADR-004 a stop held in our process was declined,")
        print("           so this venue cannot be traded through ccxt as-is.")
    return can_stop


def main() -> int:
    print(f"ccxt {ccxt.__version__}")
    results = {venue: report(venue) for venue in VENUES}

    print(f"\n{'=' * 66}\nSUMMARY\n{'=' * 66}")
    for venue, can_stop in results.items():
        print(f"  {venue:10} {'tradable' if can_stop else 'NOT tradable via ccxt'}")

    # Not a failure: this is a report, and a venue being unsuitable is a finding
    # rather than an error.
    return 0


if __name__ == "__main__":
    sys.exit(main())
