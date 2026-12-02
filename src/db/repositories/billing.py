"""Repositories for plans, subscriptions and payments.

The tenant-facing repository is owner-scoped like every other repository. Admin
reads and writes use :class:`BillingAdminRepository`, which is deliberately a
separate class: an admin query is an exception that should be visible in the
code, not an optional argument on the tenant path.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from decimal import Decimal
from typing import ClassVar

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from src.db.models.billing import Payment, Subscription, SubscriptionPlan
from src.db.models.owner import Owner
from src.db.repositories.base import OwnerScopedRepository, Repository
from src.domain.enums import (
    PaymentMethod,
    SubscriptionSource,
    SubscriptionStatus,
    UserStatus,
)


class SubscriptionPlanRepository(Repository):
    """The plan catalog is public data; it is not owner-scoped."""

    async def get(self, plan_id: int) -> SubscriptionPlan | None:
        return await self.session.get(SubscriptionPlan, plan_id)

    async def get_by_code(self, code: str) -> SubscriptionPlan | None:
        stmt = select(SubscriptionPlan).where(SubscriptionPlan.code == code)
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def list_active(self) -> Sequence[SubscriptionPlan]:
        stmt = (
            select(SubscriptionPlan)
            .where(SubscriptionPlan.is_active.is_(True))
            .order_by(SubscriptionPlan.duration_days, SubscriptionPlan.id)
        )
        return (await self.session.execute(stmt)).scalars().all()

    async def list_all(self) -> Sequence[SubscriptionPlan]:
        stmt = select(SubscriptionPlan).order_by(SubscriptionPlan.id)
        return (await self.session.execute(stmt)).scalars().all()

    async def ensure(self, code: str, **fields: object) -> SubscriptionPlan:
        stmt = (
            insert(SubscriptionPlan)
            .values(code=code, **fields)
            .on_conflict_do_nothing(index_elements=[SubscriptionPlan.code])
        )
        await self.session.execute(stmt)
        plan = await self.get_by_code(code)
        if plan is None:  # pragma: no cover - the insert above guarantees it
            raise RuntimeError(f"subscription plan {code!r} could not be created")
        return plan


class SubscriptionRepository(OwnerScopedRepository):
    model: ClassVar[type[Subscription]] = Subscription

    async def current(self) -> Subscription | None:
        """The live row, if any. Expiry is evaluated by the service, not here."""
        stmt = (
            self.scoped()
            .where(Subscription.status.in_((SubscriptionStatus.TRIALING, SubscriptionStatus.ACTIVE)))
            .order_by(Subscription.period_end.desc())
            .limit(1)
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def latest(self) -> Subscription | None:
        stmt = self.scoped().order_by(Subscription.period_end.desc()).limit(1)
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def history(self) -> Sequence[Subscription]:
        stmt = self.scoped().order_by(Subscription.period_start.desc())
        return (await self.session.execute(stmt)).scalars().all()

    async def add(self, subscription: Subscription) -> Subscription:
        return super().add(subscription)


class PaymentRepository(OwnerScopedRepository):
    model: ClassVar[type[Payment]] = Payment

    async def list(self, *, limit: int = 100) -> Sequence[Payment]:
        stmt = self.scoped().order_by(Payment.received_at.desc()).limit(limit)
        return (await self.session.execute(stmt)).scalars().all()


class BillingAdminRepository(Repository):
    """Cross-tenant billing operations. Every caller must be an admin."""

    async def get_owner(self, owner_id: int) -> Owner | None:
        return await self.session.get(Owner, owner_id)

    async def list_owners(
        self, *, search: str | None = None, limit: int = 50, offset: int = 0
    ) -> Sequence[Owner]:
        stmt = select(Owner).order_by(Owner.id.desc())
        if search:
            needle = f"%{search.strip()}%"
            stmt = stmt.where(
                Owner.username.ilike(needle) | Owner.first_name.ilike(needle)
            )
        stmt = stmt.limit(min(limit, 200)).offset(max(offset, 0))
        return (await self.session.execute(stmt)).scalars().all()

    async def count_owners(self) -> int:
        return (await self.session.execute(select(func.count()).select_from(Owner))).scalar_one()

    async def live_subscription(self, owner_id: int) -> Subscription | None:
        stmt = (
            select(Subscription)
            .where(
                Subscription.owner_id == owner_id,
                Subscription.status.in_(
                    (SubscriptionStatus.TRIALING, SubscriptionStatus.ACTIVE)
                ),
            )
            .order_by(Subscription.period_end.desc())
            .limit(1)
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def latest_subscription(self, owner_id: int) -> Subscription | None:
        stmt = (
            select(Subscription)
            .where(Subscription.owner_id == owner_id)
            .order_by(Subscription.period_end.desc())
            .limit(1)
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def list_subscriptions(self, owner_id: int) -> Sequence[Subscription]:
        stmt = (
            select(Subscription)
            .where(Subscription.owner_id == owner_id)
            .order_by(Subscription.period_start.desc())
        )
        return (await self.session.execute(stmt)).scalars().all()

    def create_subscription(
        self,
        *,
        owner_id: int,
        plan_id: int,
        period_start: dt.datetime,
        period_end: dt.datetime,
        status: SubscriptionStatus,
        source: SubscriptionSource,
        created_by: int | None,
        note: str | None = None,
    ) -> Subscription:
        row = Subscription(
            owner_id=owner_id,
            plan_id=plan_id,
            period_start=period_start,
            period_end=period_end,
            status=status,
            source=source,
            created_by=created_by,
            note=note,
        )
        self.session.add(row)
        return row

    def record_payment(
        self,
        *,
        owner_id: int,
        amount: Decimal,
        currency: str,
        method: PaymentMethod,
        reference: str | None,
        received_at: dt.datetime,
        recorded_by: int | None,
        subscription_id: int | None = None,
        note: str | None = None,
    ) -> Payment:
        row = Payment(
            owner_id=owner_id,
            subscription_id=subscription_id,
            amount=amount,
            currency=currency,
            method=method,
            reference=reference,
            received_at=received_at,
            recorded_by=recorded_by,
            note=note,
        )
        self.session.add(row)
        return row

    async def list_payments(self, owner_id: int) -> Sequence[Payment]:
        stmt = (
            select(Payment)
            .where(Payment.owner_id == owner_id)
            .order_by(Payment.received_at.desc())
        )
        return (await self.session.execute(stmt)).scalars().all()

    async def count_admins(self) -> int:
        stmt = select(func.count()).select_from(Owner).where(
            Owner.role == "admin", Owner.status == UserStatus.ACTIVE
        )
        return (await self.session.execute(stmt)).scalar_one()

    async def list_active_owner_ids(self, *, limit: int = 500) -> Sequence[int]:
        """Tenants with a live subscription and an active user row.

        The session supervisor decides separately whether a listener can start;
        this is the tenant-runtime admission list.
        """
        now = dt.datetime.now(dt.UTC)
        stmt = (
            select(Owner.id)
            .join(Subscription, Subscription.owner_id == Owner.id)
            .where(
                Owner.status == UserStatus.ACTIVE,
                Owner.is_active.is_(True),
                Subscription.status.in_(
                    (SubscriptionStatus.TRIALING, SubscriptionStatus.ACTIVE)
                ),
                Subscription.period_end > now,
            )
            .order_by(Owner.id)
            .limit(limit)
        )
        return [int(row[0]) for row in (await self.session.execute(stmt)).all()]
