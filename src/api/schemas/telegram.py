"""Telegram login, session status and channel discovery shapes."""

from __future__ import annotations

from src.api.schemas.base import ApiRequest, ApiResponse, Timestamp


class PhoneStart(ApiRequest):
    phone: str


class LoginStartOut(ApiResponse):
    login_id: str
    expires_at: Timestamp


class LoginVerify(ApiRequest):
    login_id: str
    code: str
    password: str | None = None


class LoginVerifyOut(ApiResponse):
    status: str
    phone_masked: str | None = None
    connected_at: Timestamp | None = None


class SessionOut(ApiResponse):
    status: str
    phone_masked: str | None = None
    connected_at: Timestamp | None = None
    last_seen_at: Timestamp | None = None
    last_error: str | None = None
    is_enabled: bool = True


class DialogOut(ApiResponse):
    tg_chat_id: int
    title: str | None = None
    username: str | None = None
    kind: str
    is_private: bool
    enabled: bool = False
    already_added: bool = False


class ChannelAdd(ApiRequest):
    tg_chat_id: int | None = None
    username: str | None = None
    mode: str = "monitoring"


__all__ = [
    "ChannelAdd",
    "DialogOut",
    "LoginStartOut",
    "LoginVerify",
    "LoginVerifyOut",
    "PhoneStart",
    "SessionOut",
]
