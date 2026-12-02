"""Admin operations: users, plans, subscriptions and manual payments.

Every route is protected by :data:`AdminDep`, which re-reads the role from the
database. A hidden tab is not a permission. Each mutation writes an audit row
naming the acting admin, and the last-admin guard prevents a lockout.
"""

from __future__ import annotations

from fastapi import APIRouter, Query

from src.api.deps import AdminDep, ReadDep, WriteDep
from src.api.errors import ApiError, ErrorCode
from src.api.schemas.auth import EntitlementsOut, OwnerProfile
from src.api.schemas.subscriptions import (
    AdminUserOut,
    PaymentCreate,
    PlanCreate,
    PlanOut,
    PlanPatch,
    SubscriptionAction,
    SubscriptionOut,
    UserPatch,
)
from src.billing.service import (
    audit_subscription,
    ensure_plans,
    entitlements_for_owner,
    grant,
)
from src.db.base import utcnow
from src.db.models.billing import SubscriptionPlan
from src.db.models.owner import Owner
from src.db.uow import UnitOfWork
from src.domain.entitlements import Entitlements
from src.domain.enums import AuditActor, PaymentMethod, Role, UserStatus

router = APIRouter(prefix="/admin", tags=["admin"])


def _profile(owner: Owner) -> OwnerProfile:
    return OwnerProfile(
        id=owner.id,
        telegram_user_id=owner.telegram_user_id,
        first_name=owner.first_name,
        username=owner.username,
        language=owner.language.value,
        timezone=owner.timezone,
        photo_url=owner.photo_url,
        role=owner.role.value,
        status=owner.status.value,
    )


def _plan_out(plan: SubscriptionPlan) -> PlanOut:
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


def _ent_out(ent: Entitlements) -> EntitlementsOut:
    return EntitlementsOut(
        status=ent.status.value if ent.status else None,
        period_end=ent.period_end,
        max_accounts=ent.max_accounts,
        max_channels=ent.max_channels,
        can_trade=ent.can_trade,
        can_read=ent.can_read,
        days_remaining=ent.days_remaining,
    )


async def _subscription_out(uow: UnitOfWork, owner_id: int) -> SubscriptionOut:
    entitlements = await entitlements_for_owner(uow, owner_id)
    latest = await uow.billing_admin.latest_subscription(owner_id)
    plan = await uow.plans.get(latest.plan_id) if latest else None
    return SubscriptionOut(
        status=entitlements.status.value if entitlements.status else (latest.status.value if latest else None),
        plan=_plan_out(plan) if plan else None,
        period_start=latest.period_start if latest else None,
        period_end=latest.period_end if latest else None,
        entitlements=_ent_out(entitlements),
    )


@router.get("/users", response_model=list[AdminUserOut])
async def list_users(
    admin: AdminDep,
    uow: ReadDep,
    search: str | None = Query(default=None, max_length=100),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> list[AdminUserOut]:
    owners = await uow.billing_admin.list_owners(search=search, limit=limit, offset=offset)
    out: list[AdminUserOut] = []
    for owner in owners:
        sub = await uow.billing_admin.live_subscription(owner.id)
        plan = await uow.plans.get(sub.plan_id) if sub else None
        out.append(
            AdminUserOut(
                owner=_profile(owner),
                subscription_status=sub.status.value if sub else None,
                subscription_end=sub.period_end if sub else None,
                plan_code=plan.code if plan else None,
            )
        )
    return out


@router.patch("/users/{owner_id}", response_model=AdminUserOut)
async def update_user(
    owner_id: int,
    body: UserPatch,
    admin: AdminDep,
    uow: WriteDep,
) -> AdminUserOut:
    target = await uow.owners.get(owner_id)
    if target is None:
        raise ApiError(ErrorCode.NOT_FOUND)

    before = {"role": target.role.value, "status": target.status.value}
    if body.role is not None:
        try:
            role = Role(body.role)
        except ValueError as exc:
            raise ApiError(ErrorCode.VALIDATION_FAILED, reason="invalid_role") from exc
        if target.role is Role.ADMIN and role is not Role.ADMIN:
            admins = await uow.billing_admin.count_admins()
            if admins <= 1:
                raise ApiError(ErrorCode.CONFLICT, reason="cannot_demote_last_admin")
        target.role = role
    if body.status is not None:
        try:
            status = UserStatus(body.status)
        except ValueError as exc:
            raise ApiError(ErrorCode.VALIDATION_FAILED, reason="invalid_status") from exc
        target.status = status
    await uow.audit.record(
        actor=AuditActor.ADMIN,
        actor_owner_id=admin.id,
        action="user.updated",
        entity_type="owner",
        entity_id=target.id,
        before=before,
        after={"role": target.role.value, "status": target.status.value},
    )
    sub = await uow.billing_admin.live_subscription(target.id)
    plan = await uow.plans.get(sub.plan_id) if sub else None
    return AdminUserOut(
        owner=_profile(target),
        subscription_status=sub.status.value if sub else None,
        subscription_end=sub.period_end if sub else None,
        plan_code=plan.code if plan else None,
    )


@router.get("/plans", response_model=list[PlanOut])
async def list_plans(admin: AdminDep, uow: ReadDep) -> list[PlanOut]:
    return [_plan_out(plan) for plan in await uow.plans.list_all()]


@router.post("/plans", response_model=PlanOut, status_code=201)
async def create_plan(body: PlanCreate, admin: AdminDep, uow: WriteDep) -> PlanOut:
    existing = await uow.plans.get_by_code(body.code)
    if existing is not None:
        raise ApiError(ErrorCode.CONFLICT, reason="plan_code_exists")
    plan = SubscriptionPlan(**body.model_dump())
    uow.session.add(plan)
    await uow.flush()
    await uow.audit.record(
        actor=AuditActor.ADMIN,
        actor_owner_id=admin.id,
        action="plan.created",
        entity_type="subscription_plan",
        entity_id=plan.id,
        after=body.model_dump(mode="json"),
    )
    return _plan_out(plan)


@router.patch("/plans/{plan_id}", response_model=PlanOut)
async def patch_plan(plan_id: int, body: PlanPatch, admin: AdminDep, uow: WriteDep) -> PlanOut:
    plan = await uow.plans.get(plan_id)
    if plan is None:
        raise ApiError(ErrorCode.NOT_FOUND)
    before = _plan_out(plan).model_dump(mode="json")
    for key, value in body.model_dump(exclude_unset=True).items():
        if value is not None:
            setattr(plan, key, value)
    await uow.audit.record(
        actor=AuditActor.ADMIN,
        actor_owner_id=admin.id,
        action="plan.updated",
        entity_type="subscription_plan",
        entity_id=plan.id,
        before=before,
        after=_plan_out(plan).model_dump(mode="json"),
    )
    return _plan_out(plan)


@router.post("/subscriptions", response_model=SubscriptionOut)
async def change_subscription(
    body: SubscriptionAction, admin: AdminDep, uow: WriteDep
) -> SubscriptionOut:
    await ensure_plans(uow)
    target = await uow.owners.get(body.owner_id)
    if target is None:
        raise ApiError(ErrorCode.NOT_FOUND)
    plan = await uow.plans.get_by_code(body.plan_code)
    if plan is None:
        raise ApiError(ErrorCode.NOT_FOUND, reason="plan_not_found")
    before = await uow.billing_admin.live_subscription(body.owner_id)
    try:
        row = await grant(
            uow,
            owner_id=body.owner_id,
            plan=plan,
            admin_id=admin.id,
            action=body.action,
            note=body.note,
        )
    except ValueError as exc:
        raise ApiError(ErrorCode.CONFLICT, reason=str(exc)) from exc
    await audit_subscription(
        uow,
        action=f"subscription.{body.action.lower()}",
        owner_id=body.owner_id,
        admin_id=admin.id,
        before={"status": before.status.value, "period_end": before.period_end.isoformat()}
        if before
        else None,
        after={"status": row.status.value, "period_end": row.period_end.isoformat()},
    )
    return await _subscription_out(uow, body.owner_id)


@router.post("/payments", response_model=SubscriptionOut)
async def record_payment(body: PaymentCreate, admin: AdminDep, uow: WriteDep) -> SubscriptionOut:
    target = await uow.owners.get(body.owner_id)
    if target is None:
        raise ApiError(ErrorCode.NOT_FOUND)
    try:
        method = PaymentMethod(body.method)
    except ValueError as exc:
        raise ApiError(ErrorCode.VALIDATION_FAILED, reason="invalid_payment_method") from exc
    payment = uow.billing_admin.record_payment(
        owner_id=body.owner_id,
        amount=body.amount,
        currency=body.currency,
        method=method,
        reference=body.reference,
        received_at=utcnow(),
        recorded_by=admin.id,
        subscription_id=body.subscription_id,
        note=body.note,
    )
    await uow.flush()
    await uow.audit.record(
        actor=AuditActor.ADMIN,
        actor_owner_id=admin.id,
        action="payment.recorded",
        entity_type="payment",
        entity_id=payment.id,
        after={
            "owner_id": body.owner_id,
            "amount": str(body.amount),
            "currency": body.currency,
            "method": body.method,
            "reference": body.reference,
        },
    )
    return await _subscription_out(uow, body.owner_id)


__all__ = ["router"]
