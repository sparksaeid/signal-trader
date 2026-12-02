"""What a venue can actually do -- read from the library, not from a brochure.

Two venues that both "support futures trading" differ enormously in what the
library we call can *ask* them to do, and the difference is not visible until an
order is rejected. ADR-004 turned on exactly this: ccxt cannot place any stop on
Toobit, while the same venue's own REST API can.

So capability is data, resolved in three layers:

1. :func:`from_ccxt` reads the installed ccxt's own ``has`` table -- the honest
   answer for the code path we will actually execute;
2. a per-venue correction for things ccxt declares optimistically or not at all;
3. ``exchange_account.capability_overrides``, written by the onboarding probe,
   which is how a venue that turns out to accept a trigger order gets upgraded
   permanently without an edit to this file.

:meth:`Capabilities.require_stop` is the gate. A venue that cannot hold its own
stop is refused at construction rather than at the moment a position is already
open and unprotected.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields, replace
from typing import Any

from src.exchanges.errors import NotSupportedError


@dataclass(frozen=True, slots=True)
class Capabilities:
    """One venue's answer to every question the execution layer needs to ask."""

    # -- protection --------------------------------------------------------
    #: The stop can ride on the entry order, so the venue holds it from the
    #: moment the position exists. This is the only value that makes the naked
    #: window *zero* rather than merely short.
    stop_on_entry: bool = False
    #: A stop can be placed as its own order against an existing position.
    stop_order: bool = False
    #: Trigger orders, which is how the take-profit ladder is built.
    trigger_order: bool = False
    #: Whether the venue can hold more than one take-profit for one position.
    #: MT5 holds exactly one TP per ticket; v1 sends the first target on the
    #: entry and does not attempt a ladder. False makes the bracket manager skip
    #: the ladder rather than report a protection failure for a venue limitation.
    multi_target_positions: bool = True

    # -- throughput --------------------------------------------------------
    batch_orders: bool = False
    cancel_all: bool = False

    # -- account configuration --------------------------------------------
    set_leverage: bool = False
    set_margin_mode: bool = False
    set_position_mode: bool = False

    # -- reads -------------------------------------------------------------
    fetch_positions: bool = False
    #: Whether the venue can be asked about an order by *our* id. BingX cannot
    #: (checked against ccxt 4.5.64), which matters more than it looks: after an
    #: ambiguous timeout the client order id is the only handle we hold. Where
    #: this is false the adapter has to sweep the order lists instead, so the
    #: recovery path is slower and must be written differently.
    fetch_order_by_client_id: bool = False
    #: Whether the venue will say which position mode the account is in. Without
    #: it a one-way/hedge mismatch is only discovered when an order is rejected,
    #: which on BingX reads as an unhelpful "PositionSide field" error.
    fetch_position_mode: bool = False

    # -- streams -----------------------------------------------------------
    watch_orders: bool = False
    watch_my_trades: bool = False
    watch_balance: bool = False
    watch_positions: bool = False

    # -- environment -------------------------------------------------------
    #: A demo or testnet environment exists, so phase 2 can be exercised without
    #: real money.
    demo_environment: bool = False

    # -- derived -----------------------------------------------------------

    @property
    def can_hold_stop(self) -> bool:
        """Can the venue itself hold a stop-loss, in any form?

        False means every position would depend on this process staying alive
        and its price feed staying correct -- which the client declined
        (ADR-004).
        """
        return self.stop_on_entry or self.stop_order or self.trigger_order

    @property
    def zero_naked_window(self) -> bool:
        """Is the position protected from the instant it exists?"""
        return self.stop_on_entry

    @property
    def can_stream_positions(self) -> bool:
        """Direct position stream, or enough events to synthesise one."""
        return self.watch_positions or (self.watch_orders and self.watch_my_trades)

    # -- gates -------------------------------------------------------------

    def require_stop(self, venue: str) -> None:
        """Refuse a venue that cannot protect a position. Called at construction.

        Deliberately at construction and not at order time: an adapter that
        cannot place a stop should never reach the point of having an open
        position to protect.
        """
        if not self.can_hold_stop:
            raise NotSupportedError(
                "this venue cannot hold a stop-loss order, and a stop held in "
                "our own process was declined (ADR-004)",
                venue=venue,
            )

    # -- composition -------------------------------------------------------

    def with_overrides(self, overrides: Mapping[str, Any]) -> Capabilities:
        """Apply ``exchange_account.capability_overrides``.

        An unknown key raises rather than being ignored. A typo in a JSONB column
        that silently does nothing is how a venue ends up believed capable of
        something it is not.
        """
        if not overrides:
            return self
        known = {f.name for f in fields(self)}
        unknown = set(overrides) - known
        if unknown:
            raise ValueError(f"unknown capability override(s): {', '.join(sorted(unknown))}")
        return replace(self, **{key: bool(value) for key, value in overrides.items()})

    def to_dict(self) -> dict[str, bool]:
        """For the API, so the Mini App can badge what an account can do."""
        return {key: bool(value) for key, value in asdict(self).items()}


#: ccxt's ``has`` key for each of our fields. Written out rather than inferred so
#: a rename on either side is a visible edit instead of a silent False.
_CCXT_KEYS: dict[str, str] = {
    "stop_on_entry": "createOrderWithTakeProfitAndStopLoss",
    "stop_order": "createStopOrder",
    "trigger_order": "createTriggerOrder",
    "batch_orders": "createOrders",
    "cancel_all": "cancelAllOrders",
    "set_leverage": "setLeverage",
    "set_margin_mode": "setMarginMode",
    "set_position_mode": "setPositionMode",
    "fetch_positions": "fetchPositions",
    "fetch_order_by_client_id": "fetchOrderWithClientOrderId",
    "fetch_position_mode": "fetchPositionMode",
}

_CCXT_WS_KEYS: dict[str, str] = {
    "watch_orders": "watchOrders",
    "watch_my_trades": "watchMyTrades",
    "watch_balance": "watchBalance",
    "watch_positions": "watchPositions",
}


def from_ccxt(
    rest_describe: Mapping[str, Any], ws_describe: Mapping[str, Any] | None = None
) -> Capabilities:
    """Read capabilities out of ccxt's own declarations.

    Takes whole ``describe()`` dictionaries rather than their ``has`` tables,
    because one answer -- whether a demo environment exists -- lives under
    ``urls`` instead, and a caller who has to remember to pass both is a caller
    who will eventually pass one.

    ccxt uses ``True`` for supported, ``False`` for unsupported and ``None`` for
    "not implemented here", plus the string ``'emulated'`` where it fakes a call
    client-side. Emulation is treated as **not supported**: an emulated stop is
    a stop that lives in our process, which is the thing ADR-004 ruled out.
    """
    rest_has: Mapping[str, Any] = rest_describe.get("has") or {}
    ws_has: Mapping[str, Any] = (ws_describe or {}).get("has") or {}
    values: dict[str, bool] = {
        field_name: rest_has.get(key) is True for field_name, key in _CCXT_KEYS.items()
    }
    values.update(
        {field_name: ws_has.get(key) is True for field_name, key in _CCXT_WS_KEYS.items()}
    )
    values["demo_environment"] = bool((rest_describe.get("urls") or {}).get("test"))
    return Capabilities(**values)


#: The paper adapter simulates the venue, so it can do everything -- which is the
#: point: a paper run must exercise the same code path a live run does.
PAPER = Capabilities(
    stop_on_entry=True,
    stop_order=True,
    trigger_order=True,
    multi_target_positions=True,
    batch_orders=True,
    cancel_all=True,
    set_leverage=True,
    set_margin_mode=True,
    set_position_mode=True,
    fetch_positions=True,
    fetch_order_by_client_id=True,
    fetch_position_mode=True,
    watch_orders=True,
    watch_my_trades=True,
    watch_balance=True,
    watch_positions=True,
    demo_environment=True,
)

#: What the bridge connector can do. The stop and one TP ride on the entry; the
#: broker holds them. No trigger-order ladder, no streaming, no margin-mode
#: endpoint (the terminal owns that).
MT5 = Capabilities(
    stop_on_entry=True,
    stop_order=True,
    trigger_order=False,
    multi_target_positions=False,
    batch_orders=False,
    cancel_all=False,
    set_leverage=False,
    set_margin_mode=False,
    set_position_mode=False,
    fetch_positions=True,
    fetch_order_by_client_id=True,
    fetch_position_mode=True,
    watch_orders=False,
    watch_my_trades=False,
    watch_balance=False,
    watch_positions=False,
    demo_environment=True,
)
