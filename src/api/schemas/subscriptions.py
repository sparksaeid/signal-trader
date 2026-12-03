"""Subscription and admin API shapes."""

from __future__ import annotations

from decimal import Decimal

from pydantic import Field

from src.api.schemas.auth import EntitlementsOut, OwnerProfile
from src.api.schemas.base import ApiRequest, ApiResponse, Timestamp


class PlanOut(ApiResponse):
    id: int
    code: str
    name_fa: str
    name_en: str
    duration_days: int
    price_usd: Decimal
    max_accounts: int
    max_channels: int
    is_trial: bool
    is_active: bool


class SubscriptionOut(ApiResponse):
    status: str | None = None
    plan: PlanOut | None = None
    period_start: Timestamp | None = None
    period_end: Timestamp | None = None
    entitlements: EntitlementsOut


class AdminUserOut(ApiResponse):
    owner: OwnerProfile
    subscription_status: str | None = None
    subscription_end: Timestamp | None = None
    plan_code: str | None = None
    session_status: str | None = None


class UserPatch(ApiRequest):
    role: str | None = None
    status: str | None = None


class PlanCreate(ApiRequest):
    code: str = Field(min_length=2, max_length=32)
    name_fa: str
    name_en: str
    duration_days: int = Field(gt=0, le=3650)
    price_usd: Decimal = Field(ge=0)
    max_accounts: int = Field(gt=0, le=100)
    max_channels: int = Field(gt=0, le=500)
    is_trial: bool = False
    is_active: bool = True


class PlanPatch(ApiRequest):
    name_fa: str | None = None
    name_en: str | None = None
    duration_days: int | None = Field(default=None, gt=0, le=3650)
    price_usd: Decimal | None = Field(default=None, ge=0)
    max_accounts: int | None = Field(default=None, gt=0, le=100)
    max_channels: int | None = Field(default=None, gt=0, le=500)
    is_active: bool | None = None


class SubscriptionAction(ApiRequest):
    owner_id: int
    plan_code: str
    action: str = Field(pattern="^(GRANT|EXTEND|SUSPEND|REACTIVATE|CANCEL)$")
    note: str | None = Field(default=None, max_length=2000)


class PaymentCreate(ApiRequest):
    owner_id: int
    amount: Decimal = Field(ge=0)
    currency: str = "USD"
    method: str = "manual"
    reference: str | None = Field(default=None, max_length=200)
    note: str | None = Field(default=None, max_length=2000)
    subscription_id: int | None = None


__all__ = [
    "AdminUserOut",
    "PaymentCreate",
    "PlanCreate",
    "PlanOut",
    "PlanPatch",
    "SubscriptionAction",
    "SubscriptionOut",
    "UserPatch",
]
