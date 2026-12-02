"""Seed a fresh database with plans and, optionally, one legacy owner profile.

Idempotent. In the multi-tenant platform users are created on their first
Telegram login; this script seeds the plan catalog and the process-wide system
row. If ``OWNER_TELEGRAM_ID`` is set, it also creates that legacy owner and one
risk profile so the single-owner operator scripts keep working.

    uv run python scripts/seed.py
"""

from __future__ import annotations

import asyncio
import sys

from src.billing.service import ensure_plans
from src.config.logging import configure_logging, get_logger
from src.config.settings import get_settings
from src.db.models.risk_profile import RiskProfile
from src.db.session import create_engine, create_session_factory
from src.db.uow import UnitOfWork
from src.domain.enums import Language
from src.domain.templates import CONSERVATIVE, seed_profile

log = get_logger(__name__)


async def main() -> int:
    settings = get_settings()
    configure_logging(settings)

    engine = create_engine(settings)
    factory = create_session_factory(engine)

    async with factory() as session:
        root = UnitOfWork(session, owner_id=0)
        await ensure_plans(root)
        await root.system.get()

        if settings.owner_telegram_id is None:
            await session.commit()
            print("Seeded plans and system state. Users are created at first login.")
            await engine.dispose()
            return 0

        owner = await root.owners.ensure(
            settings.owner_telegram_id,
            language=Language.FA,
            timezone=settings.timezone,
        )
        await session.flush()

        uow = UnitOfWork(session, owner_id=owner.id)
        existing_default = await uow.risk_profiles.get_default()
        created: list[str] = []
        if (
            existing_default is None
            and await uow.risk_profiles.get_by_name(CONSERVATIVE.fa) is None
        ):
            uow.risk_profiles.add(RiskProfile(**seed_profile(CONSERVATIVE)))
            created.append(CONSERVATIVE.fa)

        await session.commit()
        log.info(
            "seed.done",
            owner_id=owner.id,
            telegram_user_id=owner.telegram_user_id,
            profiles_created=created or "none (already present)",
        )

    await engine.dispose()
    print("Seeded. Add exchange accounts and channels from the Mini App.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
