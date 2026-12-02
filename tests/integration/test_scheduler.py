"""The periodic work, against a real database.

Two of these notifications were written in phase 6 and left unemitted, with the
templates already shipped and nothing to fill them. What is under test is not
that a row appears -- it is the *scheduling* behaviour that makes the row
trustworthy: exactly one summary per day however often the tick runs, and one
message per health transition rather than one per check.
"""

from __future__ import annotations

import asyncio
import datetime as dt
from decimal import Decimal

import pytest
import pytest_asyncio

from src.api.hub import Hub
from src.db.models.ops import DailyStat
from src.domain.enums import HealthStatus, NotificationKind, OutboxStatus
from src.observability import metrics
from src.runtime.scheduler import Scheduler

pytestmark = pytest.mark.asyncio


class FakePool:
    """Stands in for the adapter pool: health is whatever the test says it is."""

    def __init__(self, answers: dict[int, HealthStatus]) -> None:
        self.answers = answers
        self.calls = 0

    def __len__(self) -> int:
        return len(self.answers)

    async def check_health(self) -> dict[int, HealthStatus]:
        self.calls += 1
        return dict(self.answers)


@pytest_asyncio.fixture
async def account(session, owner):
    from src.db.models.account import ExchangeAccount
    from src.domain.enums import Environment, ExchangeCode

    row = ExchangeAccount(
        owner_id=owner.id,
        label="bingx-demo",
        exchange_code=ExchangeCode.BINGX,
        environment=Environment.TESTNET,
        is_enabled=True,
        priority=1,
        default_leverage=5,
        health_status=HealthStatus.UNKNOWN,
    )
    session.add(row)
    await session.flush()
    return row


async def queued(uow_factory, kind: NotificationKind) -> list[dict]:
    async with uow_factory.read_only() as uow:
        rows = await uow.outbox.claim_due(limit=100)
        return [row.payload for row in rows if row.kind is kind]


class TestTheDailySummary:
    async def test_one_row_however_many_ticks_run(self, uow_factory, account, session) -> None:
        """The dedupe key *is* the schedule.

        A cron entry fires only if the process is alive at the moment it is due;
        this asks a question instead, so any tick on any day can enqueue it and
        the unique index makes it land once. That is the whole reason there is no
        clock in here.
        """
        yesterday = dt.date(2026, 8, 31)
        session.add(
            DailyStat(
                owner_id=account.owner_id,
                exchange_account_id=account.id,
                stat_date=yesterday,
                timezone="Asia/Tehran",
                trades_opened=6,
                tp_count=4,
                sl_count=2,
                realized_pnl_usd=Decimal("212.40"),
                fees_usd=Decimal("11.20"),
            )
        )
        await session.flush()

        noon = dt.datetime(2026, 9, 1, 9, 0, tzinfo=dt.UTC)
        scheduler = Scheduler(uow_factory, now=lambda: noon)

        for _ in range(5):
            await scheduler.send_due_summary()

        payloads = await queued(uow_factory, NotificationKind.DAILY_SUMMARY)
        assert len(payloads) == 1, "five ticks, one summary"
        assert payloads[0]["date"] == "2026-08-31"
        assert payloads[0]["trades"] == 6
        assert payloads[0]["tp_count"] == 4
        assert payloads[0]["sl_count"] == 2

    async def test_a_day_with_nothing_in_it_sends_nothing(self, uow_factory, account) -> None:
        """A nightly "0 trades" teaches the owner to stop reading the summary,
        and then the day that matters is missed too."""
        noon = dt.datetime(2026, 9, 1, 9, 0, tzinfo=dt.UTC)
        await Scheduler(uow_factory, now=lambda: noon).send_due_summary()

        assert await queued(uow_factory, NotificationKind.DAILY_SUMMARY) == []

    async def test_it_sums_across_every_account(self, uow_factory, account, session, owner) -> None:
        from src.db.models.account import ExchangeAccount
        from src.domain.enums import Environment, ExchangeCode

        second = ExchangeAccount(
            owner_id=owner.id,
            label="bingx-live",
            exchange_code=ExchangeCode.BINGX,
            environment=Environment.LIVE,
            is_enabled=True,
            priority=2,
            default_leverage=5,
        )
        session.add(second)
        await session.flush()

        day = dt.date(2026, 8, 31)
        for acct, trades, pnl in ((account, 2, "10.00"), (second, 3, "-4.50")):
            session.add(
                DailyStat(
                    owner_id=owner.id,
                    exchange_account_id=acct.id,
                    stat_date=day,
                    timezone="Asia/Tehran",
                    trades_opened=trades,
                    realized_pnl_usd=Decimal(pnl),
                    fees_usd=Decimal("1.00"),
                )
            )
        await session.flush()

        summary = await Scheduler(uow_factory).summarise(day)

        assert summary.trades == 5
        assert summary.realized_pnl == Decimal("5.50")
        assert summary.fees == Decimal("2.00")


class TestHealthTransitions:
    async def test_the_first_healthy_check_is_a_baseline_not_an_event(
        self, uow_factory, account
    ) -> None:
        """Announcing "healthy" on every process start is noise."""
        pool = FakePool({account.id: HealthStatus.HEALTHY})
        await Scheduler(uow_factory, adapters=pool).check_health()

        assert await queued(uow_factory, NotificationKind.ACCOUNT_UNHEALTHY) == []

    async def test_going_unhealthy_is_announced_once(self, uow_factory, account) -> None:
        """A venue down for an hour is one message, not one hundred and twenty."""
        pool = FakePool({account.id: HealthStatus.HEALTHY})
        scheduler = Scheduler(uow_factory, adapters=pool)
        await scheduler.check_health()

        pool.answers[account.id] = HealthStatus.UNHEALTHY
        for _ in range(4):
            await scheduler.check_health()

        payloads = await queued(uow_factory, NotificationKind.ACCOUNT_UNHEALTHY)
        assert len(payloads) == 1
        assert payloads[0]["account"] == "bingx-demo"
        assert payloads[0]["status"] == "unhealthy"

    async def test_recovery_is_worth_saying(self, uow_factory, account) -> None:
        """ "It is fixed" is information, and the owner cannot get it any other
        way without opening the app."""
        pool = FakePool({account.id: HealthStatus.UNHEALTHY})
        scheduler = Scheduler(uow_factory, adapters=pool)
        await scheduler.check_health()

        pool.answers[account.id] = HealthStatus.HEALTHY
        await scheduler.check_health()

        payloads = await queued(uow_factory, NotificationKind.ACCOUNT_UNHEALTHY)
        assert [p["status"] for p in payloads] == ["unhealthy", "healthy"]

    async def test_the_gauge_follows_the_status(self, uow_factory, account) -> None:
        pool = FakePool({account.id: HealthStatus.UNHEALTHY})
        scheduler = Scheduler(uow_factory, adapters=pool)
        await scheduler.check_health()
        assert metrics.value_of("sst_account_healthy", account_id=str(account.id)) == 0.0

        pool.answers[account.id] = HealthStatus.HEALTHY
        await scheduler.check_health()
        assert metrics.value_of("sst_account_healthy", account_id=str(account.id)) == 1.0


class TestGauges:
    async def test_it_reads_the_numbers_an_alert_watches(self, uow_factory) -> None:
        """Read on a timer rather than written on change: a gauge only written
        on change is wrong from the moment the process restarts."""
        await Scheduler(uow_factory).refresh_gauges()

        assert metrics.value_of("sst_positions_open") == 0.0
        assert metrics.value_of("sst_positions_unprotected") == 0.0
        assert metrics.value_of("sst_kill_switch_engaged") == 0.0

    async def test_the_kill_switch_shows_up(self, uow_factory) -> None:
        async with uow_factory() as uow:
            await uow.system.engage_kill_switch(reason="test", by="owner")

        await Scheduler(uow_factory).refresh_gauges()
        assert metrics.value_of("sst_kill_switch_engaged") == 1.0

    async def test_a_pause_reaches_an_open_panel(self, uow_factory) -> None:
        """`/pause` from the bot writes no outbox row, and the published state
        compared only positions and the kill switch -- so an open Mini App said
        "running" through the whole pause. Found on the demo account, 2026-09-14."""
        hub = Hub()
        scheduler = Scheduler(uow_factory, hub=hub)
        with hub.subscribe(owner_id=uow_factory.owner_id or 0) as subscription:
            await scheduler.refresh_gauges()
            before = await asyncio.wait_for(subscription.next(), timeout=1)

            async with uow_factory() as uow:
                await uow.system.pause_until(dt.datetime.now(dt.UTC) + dt.timedelta(hours=1))
            await scheduler.refresh_gauges()
            after = await asyncio.wait_for(subscription.next(), timeout=1)

        assert before.type == "system.state"
        assert before.data["trading_allowed"] is True
        assert after.type == "system.state"
        assert after.data["trading_allowed"] is False
        assert after.data["paused_until"] is not None

    async def test_dead_notifications_are_counted(self, uow_factory) -> None:
        """Nothing retries a dead row automatically. Until this, the only way to
        learn one existed was to go and look."""
        async with uow_factory() as uow:
            row = await uow.outbox.enqueue(
                kind=NotificationKind.SYSTEM_ERROR, payload={"kind": "x"}
            )
            assert row is not None
            row.status = OutboxStatus.DEAD

        await Scheduler(uow_factory).refresh_gauges()
        assert metrics.value_of("sst_outbox_dead") == 1.0


class TestTheTick:
    async def test_one_failing_job_does_not_stop_the_others(self, uow_factory) -> None:
        """Each job is isolated on purpose.

        The gauges run first. If a failure there stopped the tick, a database
        hiccup would silently take the daily summary with it -- and the summary
        is the one thing here the owner would actually notice missing.
        """
        reached: list[str] = []

        class Exploding(Scheduler):
            async def refresh_gauges(self) -> None:
                raise RuntimeError("database is down")

            async def send_due_summary(self) -> None:
                reached.append("summary")

        await Exploding(uow_factory, tick_seconds=0.0).tick()

        assert reached == ["summary"], "the job after the failing one must still run"
