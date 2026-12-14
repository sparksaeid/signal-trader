"""Bridge-host API shapes. Only the trusted Wine bridge may call these."""

from __future__ import annotations

from typing import Any

from pydantic import Field

from src.api.schemas.base import ApiRequest, ApiResponse, Timestamp


class BridgeAccountOut(ApiResponse):
    link_id: int
    account_id: int
    label: str
    environment: str
    login: int | None = None
    server: str | None = None
    status: str
    wine_prefix: str | None = None
    last_seen_at: Timestamp | None = None
    last_error: str | None = None


class BridgeProvisionOut(ApiResponse):
    link_id: int
    account_id: int
    label: str
    environment: str
    login: int
    server: str
    password: str


class BridgeStatusIn(ApiRequest):
    status: str
    wine_prefix: str | None = None
    error: str | None = None


class BridgeCommandOut(ApiResponse):
    id: str
    seq: int
    kind: str
    expires_at: Timestamp | None = None
    payload: dict[str, Any]


class BridgeCommandsOut(ApiResponse):
    commands: list[BridgeCommandOut]
    server_time: Timestamp


class BridgeResultIn(ApiRequest):
    id: str
    status: str
    retcode: int | None = None
    ticket: int | None = None
    symbols: list[dict[str, Any]] | None = None
    order: int | None = None
    filled_volume: str | None = None
    price: str | None = None
    tick_value: str | None = None
    sl: str | None = None
    tp: str | None = None
    message: str | None = None
    reported_at: Timestamp | None = None
    #: The worker keeps the terminal's own answer for diagnosis. It is a
    #: nested object, so a strict request model that did not name it rejected
    #: every open result with "Extra inputs are not permitted" -- the order
    #: had executed at the venue, the core never heard, and the trade timed
    #: out as cancelled.
    result: dict[str, Any] | None = None
    #: `sync_account` carries the broker's live orders and positions so the
    #: closer can verify a resting order before cancelling it.
    account: dict[str, Any] | None = None
    orders: list[dict[str, Any]] | None = None
    positions: list[dict[str, Any]] | None = None
    deals: list[dict[str, Any]] | None = None


class BridgeHeartbeatIn(ApiRequest):
    link_id: int
    terminal_connected: bool = True
    account: dict[str, Any] = Field(default_factory=dict)
    positions: list[dict[str, Any]] = Field(default_factory=list)
    server_time: Timestamp | None = None


class BridgeHeartbeatOut(ApiResponse):
    ok: bool = True
    status: str


__all__ = [
    "BridgeAccountOut",
    "BridgeCommandOut",
    "BridgeCommandsOut",
    "BridgeHeartbeatIn",
    "BridgeHeartbeatOut",
    "BridgeProvisionOut",
    "BridgeResultIn",
    "BridgeStatusIn",
]
