"""The model-call ceiling, in the database rather than in memory.

``InMemoryBudget`` was always marked as correct only until the process
restarts, and that caveat is not a small one. The limit exists to bound two
things at once -- spend, and blast radius -- and a counter that resets on every
start bounds neither on the day it matters. A crash loop restarts the process;
the process resets the count; the count permits another thousand calls. A
"1000 a day" limit becomes unbounded precisely when something is already wrong.

**The day is the owner's, not UTC's.** Same rule as ``daily_stat.stat_date``: a
ceiling that resets at midnight should reset at the owner's midnight, or the
owner watches it roll over in the middle of their afternoon.

**The check and the increment are two statements, and that is honest rather
than clever.** The increment itself is atomic -- one ``INSERT ... ON CONFLICT DO
UPDATE`` -- so no count is ever lost. But two callers arriving together could
both pass the check and spend one call over the line. There is one parse worker
in this system, so that race is not reachable today; and if it ever is, being
off by one at the boundary is not the failure this class was written to prevent.
Being off by a thousand was.
"""

from __future__ import annotations

import datetime as dt

from src.config.logging import get_logger
from src.config.timezones import DEFAULT_TIMEZONE, ensure
from src.db.uow import UnitOfWorkFactory
from src.observability import metrics

log = get_logger(__name__)

#: The counter's name in ``daily_counter``. A constant because it is a key in a
#: table that will hold others.
LLM_CALLS = "llm_calls"


class DatabaseBudget:
    """A daily ceiling that survives a restart.

    The timezone is resolved once and cached, because resolving one is a disk
    read and this is called on the parse path.
    """

    def __init__(self, uow_factory: UnitOfWorkFactory, *, daily_limit: int) -> None:
        self._uow = uow_factory
        self._limit = daily_limit
        self._timezone: str | None = None
        metrics.LLM_BUDGET_LIMIT.set(daily_limit)

    async def _today(self) -> dt.date:
        if self._timezone is None:
            async with self._uow.read_only() as uow:
                owner = await uow.owners.get(uow.owner_id)
                self._timezone = owner.timezone if owner is not None else DEFAULT_TIMEZONE
        zone = await ensure(self._timezone)
        return dt.datetime.now(dt.UTC).astimezone(zone).date()

    async def allow(self) -> bool:
        """Is there anything left today.

        A limit of zero or less means "never call a model", and is answered
        without a query -- the operator who set it does not need the round trip.
        """
        if self._limit <= 0:
            return False
        day = await self._today()
        async with self._uow.read_only() as uow:
            spent = await uow.counters.get_count(name=LLM_CALLS, day=day)
        metrics.LLM_BUDGET_SPENT.set(spent)
        if spent >= self._limit:
            # Worth a line each time rather than once: the interesting question
            # when signals stop being parsed is "since when", and this answers it.
            log.warning("llm.budget_exhausted", spent=spent, limit=self._limit, day=day.isoformat())
            return False
        return True

    async def consume(self) -> None:
        """Charge one call. Atomic, so a concurrent one cannot be lost."""
        day = await self._today()
        async with self._uow() as uow:
            spent = await uow.counters.increment(name=LLM_CALLS, day=day)
        metrics.LLM_BUDGET_SPENT.set(spent)

    async def spent_today(self) -> int:
        """For ``/status`` and for the operator scripts."""
        async with self._uow.read_only() as uow:
            return await uow.counters.get_count(name=LLM_CALLS, day=await self._today())


__all__ = ["LLM_CALLS", "DatabaseBudget"]
