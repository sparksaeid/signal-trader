"""Tenant-facing subscription reads. Admin writes live under /admin."""

from __future__ import annotations

from fastapi import APIRouter

from src.api.deps import ReadDep
from src.api.errors import ApiError, ErrorCode
from src.api.schemas.auth import EntitlementsOut
from src.api.schemas.subscriptions import PlanOut, SubscriptionOut
from src.billing.service import entitlements_of
from src.db.models.billing import SubscriptionPlan
from src.domain.entitlements import Entitlements

router = APIRouter(prefix="/subscriptions", tags=["subscriptions"])


def _plan(plan: SubscriptionPlan) -> PlanOut:
    return PlanOut(
        id=plan.id,
        code=plan.code,
        name_fa=plan.name_fa,
        name_en=plan.name_en,
        duration_days=plan.duration_days,
        price_usd=plan.price_usd,
        max_accounts=plan.max_accounts,
        max_channels=plan.max_channels,
        is_trial=plan.is_trial,
        is_active=plan.is_active,
    )


def _entitlements_out(entitlements: Entitlements) -> EntitlementsOut:
    return EntitlementsOut(
        status=entitlements.status.value if entitlements.status else None,
        period_end=entitlements.period_end,
        max_accounts=entitlements.max_accounts,
        max_channels=entitlements.max_channels,
        can_trade=entitlements.can_trade,
        can_read=entitlements.can_read,
        days_remaining=entitlements.days_remaining,
    )


@router.get("/plans", response_model=list[PlanOut])
async def plans(uow: ReadDep) -> list[PlanOut]:
    return [_plan(plan) for plan in await uow.plans.list_active()]


@router.get("/me", response_model=SubscriptionOut)
async def mine(uow: ReadDep) -> SubscriptionOut:
    row = await uow.subscriptions.current()
    if row is None:
        latest = await uow.subscriptions.latest()
        if latest is None:
            entitlements = await entitlements_of(uow)
            return SubscriptionOut(
                status=None, plan=None, entitlements=_entitlements_out(entitlements)
            )
        row = latest
    plan = await uow.plans.get(row.plan_id)
    if plan is None:  # pragma: no cover - FK guarantees it
        raise ApiError(ErrorCode.INTERNAL_ERROR, reason="subscription_plan_missing")
    entitlements = await entitlements_of(uow)
    return SubscriptionOut(
        status=entitlements.status.value if entitlements.status else row.status.value,
        plan=_plan(plan),
        period_start=row.period_start,
        period_end=row.period_end,
        entitlements=_entitlements_out(entitlements),
    )


__all__ = ["router"]
