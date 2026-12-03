"""Expire stale subscriptions and wake the tenant supervisor.

The trading gate already computes the effective status from the clock, so this
task is not what makes an expired user stop. It writes the terminal status back,
audits it once, and removes the tenant from the supervisor so idle listeners do
not consume a slot forever.
"""

from __future__ import annotations

import asyncio
import datetime as dt

from sqlalchemy import select

from src.config.logging import get_logger
from src.config.settings import Settings
from src.db.models.billing import Subscription
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import AuditActor, SubscriptionStatus

log = get_logger(__name__)


class SubscriptionReaper:
    def __init__(
        self,
        *,
        settings: Settings,
        root_factory: UnitOfWorkFactory,
        wake: object,
    ) -> None:
        self._settings = settings
        self._root = root_factory
        self._wake = wake

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("subscription.reaper_failed")
            await asyncio.sleep(max(self._settings.subscription_reaper_seconds, 10))

    async def tick(self) -> int:
        now = dt.datetime.now(dt.UTC)
        async with self._root.unscoped() as uow:
            rows = (
                (
                    await uow.session.execute(
                        select(Subscription.owner_id)
                        .where(
                            Subscription.status.in_(
                                (SubscriptionStatus.TRIALING, SubscriptionStatus.ACTIVE)
                            ),
                            Subscription.period_end <= now,
                        )
                        .distinct()
                    )
                )
                .scalars()
                .all()
            )

        expired = 0
        for owner_id in rows:
            async with self._root.for_owner(int(owner_id))() as uow:
                current = await uow.subscriptions.current()
                if current is None or current.period_end > now:
                    continue
                current.status = SubscriptionStatus.EXPIRED
                await uow.audit.record(
                    actor=AuditActor.SYSTEM,
                    action="subscription.expired",
                    entity_type="subscription",
                    entity_id=current.id,
                    after={"period_end": current.period_end.isoformat()},
                )
                expired += 1
        if expired:
            log.info("subscription.expired", count=expired)
            wake = self._wake
            if hasattr(wake, "wake"):
                wake.wake()
        return expired
