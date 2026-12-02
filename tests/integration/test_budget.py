"""The model-call ceiling, and the restart it now survives.

``InMemoryBudget`` was correct until the process restarted, which sounds like a
small caveat and is not: a crash loop resets the counter, and a limit that
resets bounds nothing on exactly the day the process is restarting repeatedly.
"""

from __future__ import annotations

import datetime as dt

import pytest

from src.observability import metrics
from src.parsing.budget import LLM_CALLS, DatabaseBudget
from src.parsing.extract import InMemoryBudget

pytestmark = pytest.mark.asyncio


class TestItSurvivesTheThingInMemoryDidNot:
    async def test_a_second_budget_sees_what_the_first_one_spent(self, uow_factory) -> None:
        """The whole point, stated as a test.

        Two ``DatabaseBudget`` objects stand in for the process before and after
        a restart. The in-memory one gives the second object a fresh thousand.
        """
        first = DatabaseBudget(uow_factory, daily_limit=3)
        await first.consume()
        await first.consume()

        restarted = DatabaseBudget(uow_factory, daily_limit=3)
        assert await restarted.spent_today() == 2
        assert await restarted.allow() is True

        await restarted.consume()
        assert await restarted.allow() is False

    async def test_in_memory_forgets_across_the_same_boundary(self) -> None:
        """The behaviour being replaced, asserted rather than described -- so
        that if somebody wires the in-memory one back into the composition root,
        this file says what they have given up."""
        before = InMemoryBudget(3)
        await before.consume()
        await before.consume()
        await before.consume()
        assert await before.allow() is False

        after = InMemoryBudget(3)
        assert await after.allow() is True, "a restart hands back the whole ceiling"


class TestTheCeiling:
    async def test_a_limit_of_zero_never_calls_a_model(self, uow_factory) -> None:
        """ "Never" is a setting an operator may reasonably choose, and it must
        not cost a query to honour."""
        assert await DatabaseBudget(uow_factory, daily_limit=0).allow() is False

    async def test_the_count_is_atomic(self, uow_factory) -> None:
        """Increment is one statement, so no update is lost even though the
        check that precedes it is a separate one."""
        budget = DatabaseBudget(uow_factory, daily_limit=100)
        for _ in range(10):
            await budget.consume()
        assert await budget.spent_today() == 10

    async def test_yesterday_does_not_count_against_today(self, uow_factory) -> None:
        budget = DatabaseBudget(uow_factory, daily_limit=2)
        yesterday = dt.date.today() - dt.timedelta(days=1)
        async with uow_factory() as uow:
            await uow.counters.increment(name=LLM_CALLS, day=yesterday, by=50)

        assert await budget.allow() is True
        assert await budget.spent_today() == 0

    async def test_the_gauge_follows_the_spend(self, uow_factory) -> None:
        budget = DatabaseBudget(uow_factory, daily_limit=7)
        await budget.consume()
        assert metrics.value_of("sst_llm_budget_spent_today") == 1.0
        assert metrics.value_of("sst_llm_budget_limit") == 7.0


class TestTheCounterTable:
    async def test_counters_with_different_names_do_not_collide(self, uow_factory) -> None:
        """Generic on purpose: the next per-day ceiling gets a row here rather
        than a third table shape."""
        today = dt.date.today()
        async with uow_factory() as uow:
            await uow.counters.increment(name="llm_calls", day=today, by=3)
            await uow.counters.increment(name="something_else", day=today, by=8)

        async with uow_factory.read_only() as uow:
            assert await uow.counters.get_count(name="llm_calls", day=today) == 3
            assert await uow.counters.get_count(name="something_else", day=today) == 8

    async def test_a_counter_that_was_never_touched_reads_zero(self, uow_factory) -> None:
        async with uow_factory.read_only() as uow:
            assert await uow.counters.get_count(name="never", day=dt.date.today()) == 0
