"""Composition root.

Everything the process needs is constructed here and passed down explicitly.
There are no module-level singletons: in the reference projects those are
precisely why a proxy configured at startup silently vanished on reconnect, and
why the database layer ended up reaching into the Telegram layer.

Startup order is load-bearing and will stay that way as phases land::

    settings -> logging -> scrubber -> sentry -> metrics -> db
      -> alembic head check -> crypto canary -> preflight
      -> exchange adapters -> RECONCILE (blocking)
      -> workers -> telethon ingest LAST -> api server

The scrubber is taught every secret *before* Sentry starts, because Sentry runs
every event through it -- a value registered later is a value that has already
been transmitted.

Ingestion starts last on purpose: no signal may be acted on before the
reconciler has agreed with each exchange about what is already open.
"""

from __future__ import annotations

import asyncio
import contextlib
import signal
import time
from typing import Any

import uvicorn
from aiogram import Bot, Dispatcher

from src import __version__
from src.api.app import create_app
from src.bot import keyboards
from src.bot.context import BotContext
from src.bot.dispatcher import (
    BotRunner,
    build_bot,
    build_dispatcher,
    mount_webhook,
    register_webhook,
)
from src.bot.storage import PostgresStorage
from src.config.logging import configure_logging, get_logger
from src.config.settings import Settings, get_settings
from src.config.timezones import warm as warm_timezones
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import AuditActor, NotificationKind, NotificationTransport
from src.ingestion.listener import TelethonListener
from src.notifications.dispatcher import NullTransport, OutboxDispatcher
from src.notifications.render import Renderer
from src.notifications.telegram import TelegramFiles, TelegramTransport
from src.notifications.transport import Transport
from src.notifications.websocket import WebsocketTransport
from src.observability import metrics, sentry
from src.observability.loop import LoopLagMonitor
from src.parsing.budget import DatabaseBudget
from src.parsing.llm.chain import ProviderChain
from src.parsing.llm.openai_compat import (
    OpenAICompatProvider,
    build_fallback,
    build_provider,
)
from src.parsing.llm.port import LLMProvider
from src.parsing.worker import ParseWorker
from src.runtime.adapters import AdapterPool
from src.runtime.db import OwnerNotFoundError, SchemaOutOfDateError, open_database
from src.runtime.lifecycle import Lifecycle
from src.runtime.locks import KeyedLocks
from src.runtime.scheduler import Scheduler
from src.runtime.supervisor import Supervisor
from src.security.crypto import SecretBox
from src.security.scrub import register_secret
from src.trading.amend import SignalAmender
from src.trading.bracket import BracketManager
from src.trading.closer import Closer
from src.trading.executor import Executor
from src.trading.marks import Marks
from src.trading.reconciler import Reconciler
from src.trading.streams import StreamSupervisor
from src.trading.trailing import TrailingEngine
from src.trading.updates import OrderUpdates
from src.trading.watchdog import ProtectionWatchdog
from src.trading.worker import ExecutionWorker, MaintenanceLoop, ReconcileLoop

log = get_logger(__name__)


class Application:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.lifecycle = Lifecycle()
        self.supervisor = Supervisor(on_critical_failure=self._on_critical_failure)
        # Built here, in a sync context: create_app touches the filesystem.
        self.api = create_app(settings)
        self._server: uvicorn.Server | None = None
        #: Bounded on purpose. If parsing falls this far behind, dropping the
        #: newest id is better than growing without limit -- the worker's poll
        #: picks up anything the queue could not hold, so nothing is lost.
        self._inbox: asyncio.Queue[int] = asyncio.Queue(maxsize=1000)
        #: Parsed signals waiting to be acted on. Bounded for the same reason,
        #: and droppable for the same reason: the execution worker polls, and
        #: the poll is the contract.
        self._tradeable: asyncio.Queue[int] = asyncio.Queue(maxsize=1000)
        #: One lock per (account, symbol), shared by everything that places an
        #: order. Sharing it is the whole point -- two components each holding
        #: their own locks serialise nothing.
        self._locks = KeyedLocks()
        self._adapters: AdapterPool | None = None
        #: Built here rather than in the coroutine that needs it: loading the
        #: templates reads fifty-four files, and doing that on the event loop is
        #: the one thing the renderer exists to avoid. The zone is the app's
        #: rather than the owner's row, because reading a row needs a database
        #: that does not exist yet, and the only difference is how a timestamp
        #: reads.
        self.renderer = Renderer.load(timezone=settings.timezone)
        self._closer: Closer | None = None
        self._uow: UnitOfWorkFactory | None = None
        self._outbox: OutboxDispatcher | None = None
        self._bot: Bot | None = None
        self._bot_dispatcher: Dispatcher | None = None
        self._exit_stack = contextlib.AsyncExitStack()

    # ------------------------------------------------------------------ build
    @classmethod
    def build(cls, settings: Settings | None = None) -> Application:
        settings = settings or get_settings()
        configure_logging(settings)
        # Secrets are registered with the scrubber *before* Sentry starts, and
        # the order is the whole point: Sentry runs every event through that
        # same scrubber, so a value it has not been taught is a value that gets
        # transmitted. Nothing may report an error before this line.
        _register_secrets(settings)
        sentry.install(settings, version=__version__)
        metrics.describe_build(version=__version__, environment=settings.app_env)

        app = cls(settings)
        app._register_tasks()
        return app

    def _register_tasks(self) -> None:
        """Register supervised tasks. Phases add to this list; nothing else changes."""
        self.supervisor.add("api_server", self._run_api, critical=False)
        # Watches the loop it runs on. Not critical: a stalled loop is reported,
        # never escalated to the kill switch -- the escalation path would have to
        # run on the same stalled loop to work, and if it did run it would halt
        # trading for what may be one slow query.
        self.supervisor.add(
            "loop_monitor",
            LoopLagMonitor(
                alarm_seconds=self.settings.loop_lag_alarm_seconds,
                notify=self._loop_stalled,
            ).run,
            critical=False,
        )

    async def _register_ingestion(self, uow_factory: UnitOfWorkFactory) -> None:
        """Wire the listener and the parse worker.

        Registered at run time rather than in :meth:`_register_tasks` because
        both need a unit-of-work factory bound to the real owner, and finding
        that out is a query. A factory bound to the wrong owner reads an empty
        database and reports nothing wrong.

        Ingestion is **not** marked critical. A Telegram outage should degrade
        the system to "not reading signals", which is safe; it must not escalate
        to the kill switch and interfere with positions that are already open.
        """
        if self.settings.telethon_session_string is None:
            log.warning("ingest.disabled", reason="TELETHON_SESSION_STRING is not set")
            return

        # The owner's chain, with the configured provider behind it as the
        # answer for an empty list. `fallback` stays as it was: it is the
        # different-vendor backstop for the *configured* provider, and it only
        # comes into play when the owner has set no chain of their own.
        configured, fallback = self._build_llm()
        budget = DatabaseBudget(uow_factory, daily_limit=self.settings.llm.daily_call_limit)
        provider = self._build_chain(uow_factory, configured, budget=budget)
        worker = ParseWorker(
            uow_factory,
            self._inbox,
            provider=provider,
            fallback=fallback,
            budget=budget,
            outbound=self._tradeable,
            hub=self.api.state.hub,
        )
        listener = TelethonListener(self.settings, uow_factory, self._inbox)
        # The API needs it for the Mini App's channel picker: it is what holds
        # the Telegram session, and a second client would be a second concurrent
        # session on the owner's account. `None` until this runs, which the
        # endpoint reports as "not connected" rather than as an empty list.
        self.api.state.listener = listener

        self.supervisor.add("parse_worker", worker.run, critical=False)
        self.supervisor.add("telethon_ingest", listener.run, critical=False)

    async def _register_trading(self, uow_factory: UnitOfWorkFactory) -> None:
        """Start the venues, agree with them, then register everything that trades.

        The order in here is the plan's startup order and it is load-bearing:

        * **adapters first**, so every market is loaded before anything needs a
          tick size. ``spec()`` is synchronous so the risk engine can stay pure,
          and a lazily-loaded market would be a network call inside a database
          lock.
        * **timezones warmed**, because resolving one is a file read and the
          first mention of ``Asia/Tehran`` would otherwise happen on the event
          loop inside that same lock.
        * **reconcile, blocking**, before any worker exists. No signal may be
          acted on until we agree with each venue about what is already open,
          because every limit the gates enforce is counted from rows a crash may
          have left behind.
        * **then the workers**, and ingestion after them, which the caller
          arranges by calling this first.

        The trading tasks are **critical**. Unlike ingestion -- where an outage
        should degrade the system to "not reading signals", which is safe -- a
        watchdog or a reconciler that keeps dying means positions are being held
        without supervision, and the supervisor escalating that is correct.
        """
        pool = AdapterPool(self.settings, uow_factory)
        await pool.start()
        self._adapters = pool
        self._exit_stack.push_async_callback(pool.close)
        if not len(pool):
            log.warning("trading.disabled", reason="no exchange account started")
            return

        await self._warm_timezones(uow_factory)

        brackets = BracketManager(uow_factory, pool, lifecycle=self.lifecycle, locks=self._locks)
        trailing = TrailingEngine(uow_factory, pool, brackets)
        updates = OrderUpdates(uow_factory, brackets, trailing)
        reconciler = Reconciler(uow_factory, pool, updates, brackets)
        closer = Closer(uow_factory, pool, brackets, lifecycle=self.lifecycle, locks=self._locks)
        executor = Executor(
            uow_factory,
            pool,
            lifecycle=self.lifecycle,
            locks=self._locks,
            amender=SignalAmender(uow_factory, closer, brackets),
        )
        self._closer = closer
        # The Mini App closes positions and moves stops through the same
        # object the bot's inline buttons use. Attached here rather than at
        # build time because it needs a started adapter, and the dependency
        # answers 503 until then -- which is the truth: with no adapter there
        # is nothing to send a close to.
        self.api.state.closer = closer
        # And the executor, for the one endpoint that asks a signal to be tried
        # again. The worker re-polls an unacted signal for fifteen minutes; a
        # cause fixed after that -- a model added, an account enabled, the arm
        # switched on -- left the signal unreachable with no way to say "now".
        self.api.state.executor = executor
        watchdog = ProtectionWatchdog(uow_factory, pool, brackets, lifecycle=self.lifecycle)
        # One cache for the process, shared by the streams that fill it and the
        # API that reads it. On app.state rather than passed down, because the
        # reader is a request handler and the writer is a background task --
        # threading it through either would mean threading it through both.
        marks = Marks()
        self.api.state.marks = marks
        streams = StreamSupervisor(uow_factory, pool, updates, marks=marks, hub=self.api.state.hub)

        log.info("reconcile.startup_sweep", accounts=pool.account_ids)
        report = await reconciler.run_once()
        if not report.clean:
            log.warning(
                "reconcile.startup_found_work",
                accounts=[item.account_id for item in report.accounts],
                failures=[item.account_id for item in report.failures],
            )

        self.supervisor.add(
            "execution_worker",
            ExecutionWorker(uow_factory, self._tradeable, executor).run,
            critical=True,
        )
        self.supervisor.add("protection_watchdog", watchdog.run, critical=True)
        self.supervisor.add(
            "reconciler",
            ReconcileLoop(
                reconciler, interval=self.settings.trading.reconcile_interval_seconds
            ).run,
            critical=True,
        )
        self.supervisor.add("maintenance", MaintenanceLoop(closer).run, critical=False)
        for name, factory in streams.tasks():
            self.supervisor.add(name, factory, critical=False)
        # The live prices the Mini App draws. BingX's account socket is silent
        # between position changes, so without this every open P&L read 0.00.
        self.supervisor.add("mark_poll", streams.poll_marks, critical=False)

    async def _register_notifications(self, uow_factory: UnitOfWorkFactory) -> None:
        """The outbox drain and the bot, which share one Telegram client.

        One ``Bot``, deliberately: two would mean two sessions, two proxies to
        keep configured, and two things Telegram counts against one rate limit.

        Both tasks are non-critical. A Telegram outage must degrade this system
        to "trading, but not talking about it"; escalating it to the kill switch
        would stop trading because the chat is down, which is the wrong way
        round.
        """
        self._bot = build_bot(self.settings)
        chat_id = self.settings.owner_telegram_id

        transport: Transport
        if self._bot is not None and chat_id is not None:
            transport = TelegramTransport(self._bot, chat_id, markup_for=keyboards.for_notification)
            # The reports tab's CSV is delivered to the same chat, as a file.
            self.api.state.telegram_files = TelegramFiles(self._bot, chat_id)
        else:
            # The rows are still written, still rendered and still marked sent,
            # so nothing accumulates -- and the reason is reported once, here,
            # rather than five times per notification.
            reason = "no bot token" if self._bot is None else "no OWNER_TELEGRAM_ID"
            log.warning("notifications.undeliverable", reason=reason)
            transport = NullTransport(reason)

        transports: dict[NotificationTransport, Transport] = {
            NotificationTransport.TELEGRAM: transport,
            # Registered, and still never addressed by anything: no call site
            # passes a transport, so every row is TELEGRAM. That is the whole
            # reason `screens=` below exists -- the Mini App's live feed cannot
            # depend on a row nobody writes. Left in place because it is a real
            # seam for a second, genuinely opt-in channel.
            NotificationTransport.WEBSOCKET: WebsocketTransport(self.api.state.hub),
        }
        self._outbox = OutboxDispatcher(
            uow_factory,
            self.renderer,
            transports,
            # Every delivery, whatever its transport, also tells the open Mini
            # Apps that something changed. Without it the socket carried three
            # event types and the positions screen never refetched on a fill.
            screens=self.api.state.hub,
        )
        self.supervisor.add("outbox_dispatcher", self._outbox.run, critical=False)
        # Registered before the bot, so that whatever happens next -- including
        # a failure to start the bot -- the queue is still flushed on the way
        # out.
        self._exit_stack.push_async_callback(self._flush_outbox)

        if self._bot is None:
            return

        context = BotContext(
            uow=uow_factory,
            renderer=self.renderer,
            settings=self.settings,
            closer=self._closer,
        )
        self._bot_dispatcher = build_dispatcher(context, storage=PostgresStorage(uow_factory))
        self._exit_stack.push_async_callback(self._bot.session.close)

        secret = self.settings.telegram_webhook_secret
        base = self.settings.public_base_url
        if self.settings.is_prod and secret is not None and base.startswith("https://"):
            # Production: Telegram calls us, on the origin the Mini App already
            # uses. No second port, and no second certificate.
            mount_webhook(
                self.api, self._bot, self._bot_dispatcher, secret=secret.get_secret_value()
            )
            await register_webhook(self._bot, base_url=base, secret=secret.get_secret_value())
            return

        if self.settings.is_prod:
            log.warning(
                "bot.polling_in_production",
                detail="set TELEGRAM_WEBHOOK_SECRET and an https PUBLIC_BASE_URL for a webhook",
            )
        self.supervisor.add(
            "aiogram_bot", BotRunner(self._bot, self._bot_dispatcher).run, critical=False
        )

    async def _flush_outbox(self) -> None:
        """The last thing that happened is usually the thing worth knowing."""
        if self._outbox is not None:
            await self._outbox.drain(deadline_seconds=5.0)

    async def _loop_stalled(self, lag: float, samples: int) -> None:
        """Tell the owner the event loop stopped turning.

        Enqueued rather than sent, like every other alert here: the outbox row
        is written in a transaction and survives the process, so the message
        arrives even if this is the last thing that happens.

        There is an irony worth naming. The delivery of this notification runs
        on the same loop that is stalled, so it goes out when the loop recovers
        -- or on the next start if it does not. That is still strictly better
        than a log line nobody is reading, and the row itself is the evidence.
        """
        if self._uow is None:
            return
        detail = f"event loop late by {lag:.1f}s across {samples} consecutive samples"
        try:
            async with self._uow() as uow:
                await uow.outbox.enqueue(
                    kind=NotificationKind.SYSTEM_ERROR,
                    payload={"kind": "event_loop_stalled", "detail": detail},
                    # Bucketed by the hour: a loop that flaps all afternoon is
                    # one problem, not two hundred messages.
                    dedupe_key=f"loop_stalled:{int(time.time() // 3600)}",
                )
        except Exception:
            log.exception("loop.alarm_enqueue_failed")

    async def _warm_timezones(self, uow_factory: UnitOfWorkFactory) -> None:
        """Resolve every configured zone off the event loop, and report the bad ones.

        Not fatal. One profile with a typo should be reported rather than stop
        the process from managing the positions the other profiles opened -- and
        a trade under that profile is denied by the gate runner, loudly and by
        name, which is the right place for it to fail.
        """
        async with uow_factory.read_only() as uow:
            zones = {profile.timezone for profile in await uow.risk_profiles.list_all()}
            owner = await uow.owners.get(uow.owner_id)
            if owner is not None:
                # `/status` prints timestamps in the owner's zone, and resolving
                # one is a file read. Warmed here with the rest.
                zones.add(owner.timezone)
        problems = await warm_timezones(zones)
        if problems:
            log.error("timezone.unresolvable_profiles", problems=problems)

    def _build_chain(
        self,
        uow_factory: UnitOfWorkFactory,
        configured: LLMProvider | None,
        *,
        budget: DatabaseBudget | None = None,
    ) -> LLMProvider | None:
        """The owner's ordered list of models, read from the database.

        Which provider answers is a question that changes with the weather --
        Groq refuses roughly one call in twelve from a sanctioned address at the
        network edge, and Google geo-checks the API key rather than the
        connection -- so the order has to be something the owner can change from
        the Mini App without an edit and a restart. `ProviderChain` re-reads the
        rows on a short TTL, so a key pasted during an outage takes effect within
        seconds.

        `configured` is what it falls back to when the table is empty, which is
        every fresh install and any owner who deletes every row.
        """
        if self.settings.sst_master_key is None:
            # No master key means no stored provider key can be decrypted. The
            # configured one still works, so degrade to it rather than to
            # nothing.
            log.warning("llm.chain_disabled", reason="SST_MASTER_KEY is not set")
            return configured
        try:
            return ProviderChain(
                uow_factory,
                self.settings,
                SecretBox.from_settings_value(self.settings.sst_master_key.get_secret_value()),
                default=configured if isinstance(configured, OpenAICompatProvider) else None,
                # The daily ceiling counts one per message; a chain can make one
                # call per link. Without this, a limit of a thousand a day was a
                # thousand messages and up to four thousand calls.
                on_extra_attempt=budget.consume if budget is not None else None,
            )
        except Exception as exc:  # pragma: no cover - a bad key stops the chain, not the boot
            log.error("llm.chain_unavailable", error=str(exc))
            return configured

    def _build_llm(self) -> tuple[LLMProvider | None, LLMProvider | None]:
        """The primary model and the different-vendor fallback.

        Both may be ``None``. With no model configured the listener still records
        every message, so nothing is lost -- the messages simply wait, and a
        later run parses them. That is a better failure than guessing.
        """
        try:
            primary = build_provider(self.settings)
        except Exception as exc:
            log.error("llm.unconfigured", error=str(exc))
            return None, None
        fallback = build_fallback(self.settings)
        log.info(
            "llm.configured",
            provider=self.settings.llm.provider,
            model=primary.model,
            fallback_provider=self.settings.llm.fallback_provider,
            fallback_model=fallback.model if fallback else None,
        )
        return primary, fallback

    # ------------------------------------------------------------------- run
    async def run(self) -> None:
        missing = self.settings.missing_for_full_boot()
        log.info(
            "app.starting",
            env=self.settings.app_env,
            proxy_enabled=self.settings.proxy.enabled,
            live_trading=self.settings.trading.live_enabled,
            tasks=self.supervisor.names,
        )
        if missing:
            log.warning("app.config_incomplete", missing_env=missing)

        self._install_signal_handlers()
        self._start_metrics()
        await self._start_stack()
        log.info("app.tasks", tasks=self.supervisor.names)
        try:
            await self.supervisor.run(self.lifecycle.shutdown_event)
        finally:
            await self.shutdown()

    async def _start_stack(self) -> None:
        """Open the database once, then trading, then ingestion -- in that order.

        Ingestion is registered last because a supervised task starts the moment
        the supervisor runs, and a signal arriving before the reconciler has
        finished would be sized against exposure counts nobody had verified.
        """
        try:
            _engine, uow_factory = await self._exit_stack.enter_async_context(
                open_database(self.settings)
            )
        except (OwnerNotFoundError, SchemaOutOfDateError) as exc:
            # The API still comes up, because an operator finding out what is
            # wrong matters more than the process being tidy about exiting.
            log.error("app.database_unusable", reason=str(exc))
            return

        self._uow = uow_factory
        # The API app was built in __init__, before a database existed. This is
        # the point where its handlers become able to open a transaction; until
        # now they answer 503 rather than raising an AttributeError.
        self.api.state.uow = uow_factory
        try:
            await self._register_trading(uow_factory)
        except Exception:
            # Trading not starting is serious and worth every detail. It is not
            # a reason to leave the API and the ingestion pipeline down as well,
            # because those are how an operator finds out what happened.
            log.exception("trading.start_failed")

        # After trading, because the bot's close button needs the closer that
        # only a started account produces -- and before ingestion, because the
        # first thing a signal does is write a notification.
        await self._register_notifications(uow_factory)
        await self._register_ingestion(uow_factory)
        self._register_scheduler(uow_factory)

    def _register_scheduler(self, uow_factory: UnitOfWorkFactory) -> None:
        """Health, the daily summary, and the gauges an alert rule reads.

        Registered last because it observes everything else, and non-critical
        because none of it trades: a scheduler that dies must not stop positions
        being managed, it must only stop them being *described*.
        """
        self.supervisor.add(
            "scheduler",
            Scheduler(
                uow_factory,
                adapters=self._adapters,
                hub=self.api.state.hub,
                settings=self.settings,
            ).run,
            critical=False,
        )

    def _start_metrics(self) -> None:
        """Start the exporter, in ``run`` rather than ``build``.

        ``build`` is called by tests and by every operator script; binding a
        port there would make constructing an application a thing that can fail
        because another one is already running.
        """
        if not self.settings.metrics_enabled:
            log.info("metrics.disabled", reason="METRICS_ENABLED=false")
            return
        metrics.start_metrics_server(
            host=self.settings.metrics_host, port=self.settings.metrics_port
        )

    async def _run_api(self) -> None:
        config = uvicorn.Config(
            self.api,
            host=self.settings.api_host,
            port=self.settings.api_port,
            log_config=None,  # structlog owns logging
            access_log=False,
            lifespan="on",
        )
        self._server = uvicorn.Server(config)
        log.info("api.listening", host=config.host, port=config.port)
        await serve_gracefully(self._server)

    # -------------------------------------------------------------- shutdown
    def _install_signal_handlers(self) -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self._signal, sig.name)
            except NotImplementedError:
                # Windows: asyncio cannot add signal handlers; KeyboardInterrupt
                # in main() covers Ctrl+C there.
                signal.signal(sig, lambda *_a, _s=sig.name: self._signal(_s))

    def _signal(self, name: str) -> None:
        self.lifecycle.request_shutdown(reason=name)
        if self._server is not None:
            self._server.should_exit = True

    async def _on_critical_failure(self, task_name: str, error: BaseException) -> None:
        """A trading-critical task has died five times. Stop, persistently, and say so.

        The kill switch is engaged rather than the process merely exiting, and
        the difference is what happens next: a process that exits and is
        restarted by systemd would otherwise come straight back up and trade,
        having learned nothing. Engaging it means the restart comes up halted
        and a person has to look -- which is the right outcome when the thing
        that failed is what keeps positions supervised.

        The alert is enqueued rather than sent. Shutdown flushes the outbox, so
        it goes out on the way down; and if the process dies before that, the
        row is still there and it goes out on the next start.
        """
        log.error("app.critical_task_failed", task=task_name, error=repr(error))
        reason = f"critical task keeps failing: {task_name}"
        if self._uow is not None:
            try:
                async with self._uow() as uow:
                    await uow.system.engage_kill_switch(reason=reason, by="system")
                    await uow.audit.record(
                        actor=AuditActor.SYSTEM,
                        action="kill_switch.engaged",
                        entity_type="system_state",
                        entity_id=1,
                        after={"reason": reason, "task": task_name},
                    )
                    await uow.outbox.enqueue(
                        kind=NotificationKind.KILL_SWITCH,
                        payload={"engaged": True, "reason": reason, "by": "system"},
                        dedupe_key=f"kill_switch:{task_name}",
                    )
            except Exception:
                log.exception("app.kill_switch_failed", task=task_name)
        self.lifecycle.request_shutdown(reason=f"critical:{task_name}")
        if self._server is not None:
            self._server.should_exit = True

    async def shutdown(self) -> None:
        log.info("app.shutting_down")
        # Never cancel an in-flight order: wait for critical sections first.
        await self.lifecycle.drain(deadline_seconds=20.0)
        await self._exit_stack.aclose()
        # Last, so the scrape still answers while the drain is running -- that
        # is the window somebody watching a stuck shutdown most wants to see.
        metrics.stop_metrics_server()
        log.info("app.stopped")


#: How long the API gets to finish its own shutdown once it has been asked to.
API_GRACE_SECONDS = 10.0


async def serve_gracefully(server: Any, *, grace_seconds: float = API_GRACE_SECONDS) -> None:
    """Run a uvicorn server that stops by being asked, not by being cancelled.

    On SIGTERM two things happen at once: ``should_exit`` is set, which is
    uvicorn's own graceful stop, and the supervisor cancels every task it runs.
    For the server that cancelled its lifespan while it waited in ``receive()``,
    and Starlette logged the ``CancelledError`` as a traceback on every deploy
    and every restart -- found in the VPS journal, 2026-09-14. The server now
    finishes its own shutdown within ``grace_seconds``, and only one still
    running after that is cancelled.
    """
    serving = asyncio.ensure_future(server.serve())
    try:
        await asyncio.shield(serving)
    except asyncio.CancelledError:
        server.should_exit = True
        with contextlib.suppress(Exception, asyncio.CancelledError):
            await asyncio.wait_for(serving, timeout=grace_seconds)
        raise


def _register_secrets(settings: Settings) -> None:
    """Teach the log scrubber every live secret value we hold."""
    values: list[Any] = [
        settings.telegram_bot_token,
        settings.telegram_webhook_secret,
        settings.telegram_api_hash,
        settings.telethon_session_string,
        settings.jwt_secret,
        settings.sst_master_key,
        settings.groq_api_key,
        settings.openrouter_api_key,
        settings.gemini_api_key,
        settings.openai_compat_api_key,
    ]
    for value in values:
        if value is not None:
            register_secret(value.get_secret_value())
    register_secret(settings.database.url)
