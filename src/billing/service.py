"""Subscription services: plans, trials, grants and effective entitlements."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from src.config.logging import get_logger
from src.db.models.billing import Subscription, SubscriptionPlan
from src.db.uow import UnitOfWork
from src.domain.entitlements import (
    NONE,
    Entitlements,
    entitlements_for,
    period_end_for,
)
from src.domain.enums import (
    AuditActor,
    SubscriptionSource,
    SubscriptionStatus,
)

log = get_logger(__name__)

TRIAL_CODE = "trial"
MONTHLY_CODE = "monthly"
QUARTERLY_CODE = "quarterly"

_STARTER_PLANS: tuple[dict[str, object], ...] = (
    {
        "code": TRIAL_CODE,
        "name_fa": "دوره آزمایشی",
        "name_en": "Trial",
        "duration_days": 7,
        "price_usd": Decimal("0"),
        "max_accounts": 1,
        "max_channels": 3,
        "is_trial": True,
    },
    {
        "code": MONTHLY_CODE,
        "name_fa": "ماهانه",
        "name_en": "Monthly",
        "duration_days": 30,
        "price_usd": Decimal("29"),
        "max_accounts": 2,
        "max_channels": 10,
        "is_trial": False,
    },
    {
        "code": QUARTERLY_CODE,
        "name_fa": "سه‌ماهه",
        "name_en": "Quarterly",
        "duration_days": 90,
        "price_usd": Decimal("75"),
        "max_accounts": 3,
        "max_channels": 20,
        "is_trial": False,
    },
)


async def ensure_plans(uow: UnitOfWork) -> None:
    """Idempotently seed the starter catalog. Admin edits are preserved."""
    for plan in _STARTER_PLANS:
        await uow.plans.ensure(str(plan["code"]), **{k: v for k, v in plan.items() if k != "code"})


async def entitlements_of(uow: UnitOfWork, *, now: dt.datetime | None = None) -> Entitlements:
    """The current tenant's entitlements, from its live subscription row."""
    row = await uow.subscriptions.current()
    if row is None:
        return NONE
    plan = await uow.plans.get(row.plan_id)
    if plan is None:  # pragma: no cover - FK guarantees it
        return NONE
    return entitlements_for(
        stored=row.status,
        period_end=row.period_end,
        max_accounts=plan.max_accounts,
        max_channels=plan.max_channels,
        now=now,
    )


async def entitlements_for_owner(
    uow: UnitOfWork, owner_id: int, *, now: dt.datetime | None = None
) -> Entitlements:
    """The same calculation for an explicit owner, used by the runtime and admin."""
    row = await uow.billing_admin.live_subscription(owner_id)
    if row is None:
        latest = await uow.billing_admin.latest_subscription(owner_id)
        if latest is None:
            return NONE
        row = latest
    plan = await uow.plans.get(row.plan_id)
    if plan is None:
        return NONE
    return entitlements_for(
        stored=row.status,
        period_end=row.period_end,
        max_accounts=plan.max_accounts,
        max_channels=plan.max_channels,
        now=now,
    )


async def start_trial(
    uow: UnitOfWork,
    *,
    owner_id: int,
    trial_days: int,
    now: dt.datetime | None = None,
) -> Subscription | None:
    """Give a first-time user a trial, once.

    A user who has ever had any subscription does not get a second trial. The
    rule is checked against history, not the current status.
    """
    if trial_days <= 0:
        return None
    existing = await uow.billing_admin.latest_subscription(owner_id)
    if existing is not None:
        return None
    plan = await uow.plans.get_by_code(TRIAL_CODE)
    if plan is None:
        return None
    moment = now or dt.datetime.now(dt.UTC)
    row = uow.billing_admin.create_subscription(
        owner_id=owner_id,
        plan_id=plan.id,
        period_start=moment,
        period_end=moment + dt.timedelta(days=trial_days),
        status=SubscriptionStatus.TRIALING,
        source=SubscriptionSource.TRIAL,
        created_by=None,
        note="automatic trial",
    )
    return row


async def grant(
    uow: UnitOfWork,
    *,
    owner_id: int,
    plan: SubscriptionPlan,
    admin_id: int,
    action: str,
    now: dt.datetime | None = None,
    note: str | None = None,
) -> Subscription:
    """Grant, extend, suspend, reactivate or cancel one user's access."""
    moment = now or dt.datetime.now(dt.UTC)
    current = await uow.billing_admin.live_subscription(owner_id)
    latest = current or await uow.billing_admin.latest_subscription(owner_id)

    if action in ("SUSPEND", "CANCEL"):
        if latest is None:
            raise ValueError("this user has no subscription to change")
        latest.status = (
            SubscriptionStatus.SUSPENDED if action == "SUSPEND" else SubscriptionStatus.CANCELED
        )
        if action == "CANCEL":
            latest.canceled_at = moment
        latest.note = note or latest.note
        return latest

    if action == "REACTIVATE":
        if latest is None:
            raise ValueError("this user has no subscription to reactivate")
        if latest.period_end <= moment:
            latest.period_start = moment
            latest.period_end = period_end_for(duration_days=plan.duration_days, start=moment)
        latest.status = SubscriptionStatus.ACTIVE
        latest.source = SubscriptionSource.ADMIN
        latest.note = note or latest.note
        return latest

    # GRANT and EXTEND share the same period arithmetic; the difference is only
    # whether an existing live row is reused.
    start = moment
    new_end = period_end_for(
        duration_days=plan.duration_days,
        start=start,
        current_end=current.period_end if current is not None else None,
    )
    if current is not None:
        current.plan_id = plan.id
        current.period_end = new_end
        current.status = SubscriptionStatus.ACTIVE
        current.source = SubscriptionSource.ADMIN
        current.note = note or current.note
        current.created_by = admin_id
        return current

    return uow.billing_admin.create_subscription(
        owner_id=owner_id,
        plan_id=plan.id,
        period_start=start,
        period_end=new_end,
        status=SubscriptionStatus.ACTIVE,
        source=SubscriptionSource.ADMIN,
        created_by=admin_id,
        note=note,
    )


async def audit_subscription(
    uow: UnitOfWork,
    *,
    action: str,
    owner_id: int,
    admin_id: int | None,
    before: dict | None,
    after: dict | None,
) -> None:
    await uow.audit.record(
        actor=AuditActor.ADMIN if admin_id is not None else AuditActor.SYSTEM,
        action=action,
        entity_type="subscription",
        entity_id=owner_id,
        before=before,
        after=after,
    )
