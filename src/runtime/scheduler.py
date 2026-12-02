"""The periodic work that is nobody else's job.

Three things, and they have nothing in common except that something has to
notice the time:

* **health** -- ask each venue whether the credentials still work, and tell the
  owner the first time the answer changes to no;
* **the daily summary** -- what the day did, once the day is over;
* **the gauges** -- open positions, unprotected positions, queued notifications,
  the kill switch. Read on a timer rather than written on change, because a
  gauge that is only written on change is wrong from the moment the process
  restarts until the next thing happens;
* **balances** -- one row per account per health check, kept as history;
* **the dead man's switch** -- one GET per five minutes to a monitor that
  lives outside this box, so an expired VPS or a stopped process is an
  alert within minutes instead of a discovery by a human days later.

The last one existed as a table since phase 1 and nothing had ever written to
it, which came to light when the Mini App's dashboard needed an equity figure
and found nothing to read. It is recorded on the health tick because that is
already a round trip to the venue, and because a balance is only interesting
next to the health of the account holding it.

**The daily summary has no cron in it, on purpose.** It runs on the same short
tick as everything else and asks a different question: *has the owner's calendar
date changed since the last summary I sent*. A cron entry that fires at midnight
fires only if the process is running at midnight, and this one runs on a Windows
VPS that reboots for updates. Here the schedule is the dedupe key -- the outbox
has a unique index on it, so ``daily_summary:2026-09-01`` can be enqueued from
any tick, on any day, by any restart, and lands exactly once. A process that was
down at midnight sends the summary when it comes back, which is the behaviour
somebody actually wants.

**Health changes are edges, not levels.** A venue that has been unreachable for
an hour is one notification, not one hundred and twenty. The transition back to
healthy is worth saying too, because "it is fixed" is information.

**Every value is copied out inside its transaction.** The same rule
``reporting.queries`` states at the top of its own module, and it caught two
bugs in this file while it was being written: an ORM instance read in one
transaction raises ``DetachedInstanceError`` the moment anything is asked of it
afterwards, and it does so *lazily* -- one line below the ``async with``, which
is exactly why the mistake survives being written.
"""

from __future__ import annotations

import asyncio
import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal

from src.api.hub import Hub
from src.config.logging import get_logger
from src.config.settings import Settings
from src.config.timezones import DEFAULT_TIMEZONE, ensure
from src.db.models.account import BalanceSnapshot
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import HealthStatus, NotificationKind, OutboxStatus, TradeStatus
from src.net.http import make_async_client
from src.observability import metrics
from src.runtime.adapters import AdapterPool

log = get_logger(__name__)

#: How often the tick runs. Everything below is expressed as a multiple of it.
TICK_SECONDS = 30.0
#: Health is a network round trip per account; five minutes is often enough to
#: catch a revoked key long before the next signal, and rare enough that it is
#: not itself load.
HEALTH_EVERY = 300.0
#: Cheap enough to do on every tick, and the numbers an alert watches.
GAUGE_EVERY = TICK_SECONDS
#: The dead-man's switch cadence. A ping every thirty seconds is traffic on
#: somebody else's server for no information: a missed *five-minute* ping is
#: already the absence of a process that has been dead for that long, and the
#: monitor's grace period on top of it keeps the alarm quiet during restarts.
PING_EVERY = 300.0


@dataclass(frozen=True, slots=True)
class DaySummary:
    """One day, summed across every account."""

    date: dt.date
    trades: int = 0
    tp_count: int = 0
    sl_count: int = 0
    realized_pnl: Decimal = Decimal(0)
    fees: Decimal = Decimal(0)
    open_positions: int = 0

    @property
    def empty(self) -> bool:
        """Nothing happened. Worth knowing, and not worth a message."""
        return self.trades == 0 and self.tp_count == 0 and self.sl_count == 0

    def payload(self) -> dict[str, object]:
        return {
            "date": self.date.isoformat(),
            "trades": self.trades,
            "tp_count": self.tp_count,
            "sl_count": self.sl_count,
            "realized_pnl": str(self.realized_pnl),
            "fees": str(self.fees),
            "open_positions": self.open_positions,
        }


class Scheduler:
    """A supervised task that ticks, and decides what is due.

    ``adapters`` is optional: with no account started there is nothing to health
    check, and the summary and the gauges still make sense.
    """

    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        *,
        adapters: AdapterPool | None = None,
        hub: Hub | None = None,
        tick_seconds: float = TICK_SECONDS,
        health_every: float = HEALTH_EVERY,
        settings: Settings | None = None,
        now: Callable[[], dt.datetime] | None = None,
    ) -> None:
        self._uow = uow_factory
        self._adapters = adapters
        #: Where live updates go, when there is one. Optional so the corpus
        #: harness and the tests can run a scheduler with no API attached.
        self._hub = hub
        #: The last numbers published, so a tick that changed nothing sends
        #: nothing. A feed that repeats itself every thirty seconds trains the
        #: client to ignore it, and costs a phone its battery for no news.
        self._last_published: tuple[int, int, bool, bool] | None = None
        self._tick = tick_seconds
        self._health_every = health_every
        self._settings = settings
        self._since_ping = PING_EVERY  # due immediately on the first tick
        self._now = now or (lambda: dt.datetime.now(dt.UTC))
        self._since_health = health_every  # due immediately on the first tick
        self._known_health: dict[int, HealthStatus] = {}

    # ------------------------------------------------------------------ run
    async def run(self) -> None:
        log.info("scheduler.started", tick_seconds=self._tick, health_every=self._health_every)
        # Tick first, sleep after. Sleeping first left every gauge *absent* for
        # the first half minute of the process's life, and an absent gauge is
        # not the same as a zero one: `sst_positions_unprotected` missing means
        # an alert rule has nothing to evaluate, exactly during the window after
        # a restart when somebody most wants to know. Found by scraping a real
        # boot rather than by a test, which would have shared the assumption.
        while True:
            await self.tick()
            await asyncio.sleep(self._tick)

    async def tick(self) -> None:
        """One pass. Each job is isolated: one failing must not stop the others."""
        self._since_health += self._tick
        self._since_ping += self._tick

        for name, job in (
            ("gauges", self.refresh_gauges),
            ("health", self._health_if_due),
            ("monitor_ping", self.ping_monitor),
            ("daily_summary", self.send_due_summary),
        ):
            try:
                await job()
            except Exception:
                log.exception("scheduler.job_failed", job=name)

    async def _health_if_due(self) -> None:
        if self._since_health < self._health_every:
            return
        self._since_health = 0.0
        await self.check_health()
        await self.snapshot_balances()

    # --------------------------------------------------------- dead man's switch
    async def ping_monitor(self) -> None:
        """Prove the process is alive to a monitor that lives outside this box.

        Every other check in this file dies with the process: when the whole
        machine goes dark -- an expired VPS above all, which nobody can code
        around -- the *absence* of this ping is the only signal left, and the
        monitor delivers it through its own infrastructure. Which is why the
        failure path is deliberately uninteresting: a ping that cannot get out
        is logged and dropped, never retried into a wall, and never -- ever --
        allowed to make the process unhealthy, because trading on a machine
        whose monitor frowns at it is still better than no bot at all.
        """
        if self._since_ping < PING_EVERY:
            return
        settings = self._settings
        if settings is None or not settings.monitoring.enabled or not settings.monitoring.ping_url:
            return
        self._since_ping = 0.0
        url = settings.monitoring.ping_url
        try:
            async with make_async_client(
                settings, "monitoring", timeout=settings.monitoring.timeout_seconds
            ) as client:
                response = await client.get(url)
        except Exception as exc:
            log.debug("scheduler.monitor_ping_failed", error=str(exc))
            return
        if response.status_code != 200:
            # healthchecks.io answers 200 on a good ping; anything else is
            # worth the log line and nothing more.
            log.warning("scheduler.monitor_ping_rejected", code=response.status_code)

    # --------------------------------------------------------------- health
    async def check_health(self) -> None:
        """Ask every venue, and report the accounts whose answer changed."""
        if self._adapters is None or not len(self._adapters):
            return

        found = await self._adapters.check_health()
        for account_id, status in found.items():
            metrics.ACCOUNT_HEALTHY.labels(account_id=str(account_id)).set(
                1 if status is HealthStatus.HEALTHY else 0
            )
            previous = self._known_health.get(account_id)
            if previous == status:
                continue
            self._known_health[account_id] = status
            # The first observation is the baseline, not an event. Announcing
            # "healthy" to the owner on every process start is noise, and
            # announcing "unhealthy" before anything has been tried is a lie.
            if previous is None and status is HealthStatus.HEALTHY:
                continue
            await self._announce_health(account_id, status)

    async def snapshot_balances(self) -> None:
        """Record what each venue says it holds.

        History rather than a mutable row, which is the point the model has been
        making since phase 1: an equity curve built from real balances is
        evidence, and one reconstructed from our own trade records would agree
        with our own trade records by construction -- so a discrepancy between
        our P&L and the venue's would be invisible exactly when it matters.

        The settle asset is stored as the venue names it. BingX's demo settles
        in **VST**, and code that assumed USDT would read a zero balance, size
        every position at zero and place no orders at all, without raising
        anything.
        """
        if self._adapters is None or not len(self._adapters):
            return

        for account_id in list(self._adapters.account_ids):
            adapter = self._adapters.find(account_id)
            if adapter is None:
                continue
            try:
                balance = await adapter.fetch_balance()
            except Exception as exc:
                # An unreachable venue is already reported by the health check
                # next door. Missing one balance sample is not worth a second
                # alarm about the same outage.
                log.debug("scheduler.balance_unavailable", account_id=account_id, error=str(exc))
                continue

            async with self._uow() as uow:
                uow.session.add(
                    BalanceSnapshot(
                        owner_id=self._uow.owner_id,
                        exchange_account_id=account_id,
                        asset=balance.settle_asset,
                        free=balance.free,
                        used=balance.used,
                        total=balance.free + balance.used,
                        equity_usd=balance.free + balance.used,
                    )
                )

    async def _announce_health(self, account_id: int, status: HealthStatus) -> None:
        async with self._uow() as uow:
            account = await uow.accounts.get(account_id)
            if account is None:  # pragma: no cover - it was just health-checked
                return
            since = account.last_health_at
            await uow.outbox.enqueue(
                kind=NotificationKind.ACCOUNT_UNHEALTHY,
                payload={
                    "account": account.label,
                    "status": status.value,
                    "error": account.health_error or "",
                    "since": since.isoformat() if since is not None else "",
                },
                # One row per account per state. A venue down for an hour is one
                # message; a recovery followed by a second failure is two.
                dedupe_key=(
                    f"health:{account_id}:{status.value}:"
                    f"{since.isoformat() if since is not None else 'never'}"
                ),
            )
        log.info("scheduler.health_changed", account_id=account_id, status=status.value)

    # -------------------------------------------------------------- gauges
    async def refresh_gauges(self) -> None:
        """Read the numbers an alert rule watches, and publish them.

        Deliberately a read rather than an increment at each site. The counters
        elsewhere say what happened; these say what *is*, and the only way to be
        sure of that after a restart is to look.
        """
        # Every value is copied out *inside* the transaction, for the reason
        # ``reporting.queries`` states at the top of its own module: an ORM
        # instance read in one transaction cannot be asked anything after that
        # transaction closes. Reading ``state.kill_switch_engaged`` one line
        # below the ``async with`` raises ``DetachedInstanceError``, and it does
        # so lazily -- which is how it survives being written.
        async with self._uow.read_only() as uow:
            state = await uow.system.get()
            engaged = bool(state.kill_switch_engaged)
            allowed = bool(state.is_trading_allowed)
            paused_until = state.soft_pause_until
            active = await uow.trades.get_active()
            open_count = len(active)
            # The *sharp* definition of unprotected, matching
            # ``ix_trade_unprotected`` and the watchdog: a trade that actually
            # holds a position and has no confirmed stop. Deliberately narrower
            # than ``StatusSnapshot.has_unprotected_position``, which counts any
            # active trade -- correct for a screen, wrong for an alert, because a
            # signal spends its first second in ``pending`` with no stop yet and
            # that is not an incident.
            unprotected = sum(
                1
                for trade in active
                if trade.status in (TradeStatus.OPEN, TradeStatus.SCALING_OUT)
                and not trade.sl_confirmed
            )
            pending = await uow.outbox.count_pending()
            dead = await uow.outbox.count_by_status(OutboxStatus.DEAD)

        metrics.KILL_SWITCH.set(1 if engaged else 0)
        metrics.POSITIONS_OPEN.set(open_count)
        metrics.POSITIONS_UNPROTECTED.set(unprotected)
        metrics.OUTBOX_PENDING.set(pending)
        metrics.OUTBOX_DEAD.set(dead)

        # The same three numbers, to anyone watching the app. Published only on
        # a change: every meaningful *event* already reaches the client through
        # the outbox, so this exists for the states that change without one --
        # a position closing on the venue, a stop the watchdog re-placed.
        #
        # That sentence was aspirational until the outbox dispatcher started
        # publishing every delivery to the hub. Before it, no `notification.*`
        # frame reached the client at all and this level comparison was the
        # *only* thing telling the app anything -- which is why an open and a
        # close inside one tick, netting to the same count, showed nothing.
        # If the dispatcher's publish is ever removed, this becomes the sole
        # channel again and this comparison has to become edge-triggered.
        #
        # Whether trading is allowed is part of it. A `/pause` from the bot, a
        # `/resume`, and a pause running out all change it without an outbox row,
        # and the open panel went on saying "running" through the whole pause.
        current = (open_count, unprotected, engaged, allowed)
        if self._hub is not None and current != self._last_published:
            self._last_published = current
            self._hub.publish(
                "system.state",
                {
                    "positions_open": open_count,
                    "positions_unprotected": unprotected,
                    "kill_switch": engaged,
                    "trading_allowed": allowed,
                    "paused_until": paused_until.isoformat() if paused_until else None,
                },
                owner_id=self._uow.owner_id or 0,
            )

    # ------------------------------------------------------- daily summary
    async def send_due_summary(self) -> None:
        """Enqueue yesterday's summary, once the owner's date has rolled over.

        Idempotent by construction: the dedupe key is the date, and the outbox
        has a unique index on it. Calling this every thirty seconds all day
        writes exactly one row.
        """
        async with self._uow.read_only() as uow:
            owner = await uow.owners.get(uow.owner_id)
            timezone = owner.timezone if owner is not None else DEFAULT_TIMEZONE

        # ``ensure`` rather than ``local_date``, and the difference is a thread
        # hop. Resolving a zone reads the tz database off disk, which is a
        # blocking read -- once, then cached for the life of the process, but
        # this runs on the event loop every tick and the composition root only
        # warms the owner's zone when an exchange account started. On a box with
        # none configured that first tick would block the loop the monitor next
        # door exists to complain about.
        zone = await ensure(timezone)
        closed = self._now().astimezone(zone).date() - dt.timedelta(days=1)

        summary = await self.summarise(closed)
        if summary.empty:
            # A day with no trades is a day with nothing to report. The owner
            # already knows the bot is running; a nightly "0 trades" trains them
            # to stop reading it, and then the day that matters is missed too.
            return

        async with self._uow() as uow:
            row = await uow.outbox.enqueue(
                kind=NotificationKind.DAILY_SUMMARY,
                payload=summary.payload(),
                dedupe_key=f"daily_summary:{closed.isoformat()}",
            )
        if row is not None:
            log.info("scheduler.daily_summary", date=closed.isoformat(), trades=summary.trades)

    async def summarise(self, day: dt.date) -> DaySummary:
        """Sum one calendar day across every account."""
        trades = tp = sl = 0
        pnl = Decimal(0)
        fees = Decimal(0)

        async with self._uow.read_only() as uow:
            accounts = await uow.accounts.list_enabled()
            for account in accounts:
                stat = await uow.daily_stats.for_date(exchange_account_id=account.id, stat_date=day)
                if stat is None:
                    continue
                trades += stat.trades_opened
                tp += stat.tp_count
                sl += stat.sl_count
                pnl += stat.realized_pnl_usd
                fees += stat.fees_usd
            open_positions = len(await uow.trades.get_active())

        return DaySummary(
            date=day,
            trades=trades,
            tp_count=tp,
            sl_count=sl,
            realized_pnl=pnl,
            fees=fees,
            open_positions=open_positions,
        )


__all__ = ["GAUGE_EVERY", "HEALTH_EVERY", "TICK_SECONDS", "DaySummary", "Scheduler"]
