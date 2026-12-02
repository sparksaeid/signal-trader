"""Test-only entitlement seeding.

The billing gate is real in production, so tests that exercise an unrelated
endpoint still need a paying tenant. This helper writes a plan and an active
subscription for the owner the test just created.
"""

from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from src.db.base import utcnow
from src.db.models.billing import Subscription, SubscriptionPlan
from src.db.models.owner import Owner
from src.domain.enums import SubscriptionSource, SubscriptionStatus


async def seed_subscription(
    session: AsyncSession,
    owner: Owner,
    *,
    max_accounts: int = 20,
    max_channels: int = 50,
) -> Subscription:
    plan = SubscriptionPlan(
        code=f"test-{owner.id}-{uuid.uuid4().hex[:8]}",
        name_fa="تست",
        name_en="Test",
        duration_days=30,
        price_usd=0,
        max_accounts=max_accounts,
        max_channels=max_channels,
    )
    session.add(plan)
    await session.flush()
    now = utcnow()
    row = Subscription(
        owner_id=owner.id,
        plan_id=plan.id,
        status=SubscriptionStatus.ACTIVE,
        period_start=now - dt.timedelta(days=1),
        period_end=now + dt.timedelta(days=30),
        source=SubscriptionSource.ADMIN,
    )
    session.add(row)
    await session.flush()
    return row
