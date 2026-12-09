"""One tenant's trading and ingestion runtime.

The platform process hosts one ``TenantRuntime`` per admitted user. Each runtime
is built with a unit-of-work factory bound to that tenant, so every repository it
touches is scoped by construction. The tenant does not own the API, the bot or the
global scheduler; those are platform services.

The runtime is deliberately a separate class from ``Application``. The old
single-owner composition remains for scripts and its test suite; production
composes this one.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup

from src.api.hub import Hub
from src.billing.service import entitlements_of
from src.config.logging import get_logger
from src.config.settings import Settings
from src.db.base import utcnow
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import (
    Language,
    NotificationKind,
    NotificationTransport,
    TelegramSessionStatus,
)
from src.ingestion.listener import TelethonListener
from src.notifications.dispatcher import NullTransport, OutboxDispatcher
from src.notifications.render import Renderer
from src.notifications.telegram import TelegramTransport
from src.notifications.transport import Transport
from src.notifications.websocket import WebsocketTransport
from src.parsing.budget import DatabaseBudget
from src.parsing.llm.chain import ProviderChain
from src.parsing.llm.openai_compat import OpenAICompatProvider, build_fallback, build_provider
from src.parsing.llm.port import LLMProvider
from src.parsing.worker import ParseWorker
from src.runtime.adapters import AdapterPool
from src.runtime.lifecycle import Lifecycle
from src.runtime.locks import KeyedLocks
from src.security.crypto import SecretBox
from src.trading.amend import SignalAmender
from src.trading.bracket import BracketManager
from src.trading.closer import Closer
from src.trading.executor import Executor
from src.trading.marks import Marks
from src.trading.reconciler import Reconciler
from src.trading.streams import StreamSupervisor
from src.trading.targets import TargetManager
from src.trading.trailing import TrailingEngine
from src.trading.updates import OrderUpdates
from src.trading.watchdog import ProtectionWatchdog
from src.trading.worker import ExecutionWorker, MaintenanceLoop, ReconcileLoop

log = get_logger(__name__)

#: How long a failed tenant task waits before its next attempt.
BACKOFF_MAX_SECONDS = 60.0


@dataclass(frozen=True, slots=True)
class SessionSnapshot:
    """The fields the listener needs, copied before the read transaction ends.

    An ORM row is expired when its session rolls back; touching it afterwards
    raised ``Instance <Owner> is not bound to a Session`` and every tenant
    stopped one cycle after it started.
    """

    id: int
    session_ct: bytes
    key_version: int
    status: TelegramSessionStatus


class TenantRuntime:
    def __init__(
        self,
        *,
        settings: Settings,
        root_factory: UnitOfWorkFactory,
        owner_id: int,
        hub: Hub,
        marks: Marks,
        renderer: Renderer,
        bot: Bot | None,
    ) -> None:
        self.settings = settings
        self.owner_id = owner_id
        self.uow = root_factory.for_owner(owner_id)
        self.hub = hub
        self.marks = marks
        self.renderer = renderer
        self.bot = bot
        self.lifecycle = Lifecycle()
        self._tasks: list[asyncio.Task[None]] = []
        self._stop = asyncio.Event()
        self._inbox: asyncio.Queue[int] = asyncio.Queue(maxsize=1000)
        self._tradeable: asyncio.Queue[int] = asyncio.Queue(maxsize=1000)
        self._locks = KeyedLocks()
        self._pool: AdapterPool | None = None
        self.listener: TelethonListener | None = None
        self.closer: Closer | None = None
        self.executor: Executor | None = None
        self._parse: ParseWorker | None = None
        self._outbox: OutboxDispatcher | None = None
        self._chat_id: int = 0
        self.failed = False
        self.last_error: str | None = None
        self.started_at = utcnow()

    # ---------------------------------------------------------------- lifecycle

    async def start(self) -> None:
        async with self.uow.read_only() as uow:
            owner = await uow.owners.get(self.owner_id)
            session = await uow.telegram.current()
            entitlements = await entitlements_of(uow)
            chat_id = int(owner.telegram_user_id) if owner is not None else None
            snapshot = (
                SessionSnapshot(
                    id=int(session.id),
                    session_ct=bytes(session.session_ct),
                    key_version=int(session.key_version),
                    status=session.status,
                )
                if session is not None
                else None
            )
        if chat_id is None:
            raise RuntimeError(f"tenant {self.owner_id} has no owner row")
        if not entitlements.can_trade:
            raise RuntimeError(f"tenant {self.owner_id} has no active subscription")
        self.set_chat_id(chat_id)

        pool = AdapterPool(self.settings, self.uow)
        await pool.start()
        self._pool = pool

        if len(pool):
            brackets = BracketManager(self.uow, pool, lifecycle=self.lifecycle, locks=self._locks)
            trailing = TrailingEngine(self.uow, pool, brackets)
            updates = OrderUpdates(self.uow, brackets, trailing)
            reconciler = Reconciler(self.uow, pool, updates, brackets)
            closer = Closer(
                self.uow,
                pool,
                brackets,
                updates=updates,
                lifecycle=self.lifecycle,
                locks=self._locks,
            )
            executor = Executor(
                self.uow,
                pool,
                lifecycle=self.lifecycle,
                locks=self._locks,
                amender=SignalAmender(self.uow, closer, brackets),
            )
            watchdog = ProtectionWatchdog(self.uow, pool, brackets, lifecycle=self.lifecycle)
            streams = StreamSupervisor(self.uow, pool, updates, marks=self.marks, hub=self.hub)
            targets = TargetManager(self.uow, pool, closer)
            self.closer = closer
            self.executor = executor

            report = await reconciler.run_once()
            if not report.clean:
                log.warning(
                    "tenant.reconcile_found_work",
                    owner_id=self.owner_id,
                    accounts=[item.account_id for item in report.accounts],
                )

            self._add("execution", ExecutionWorker(self.uow, self._tradeable, executor).run)
            self._add("watchdog", watchdog.run)
            self._add("targets", targets.run)
            self._add(
                "reconcile",
                ReconcileLoop(
                    reconciler,
                    interval=self.settings.trading.reconcile_interval_seconds,
                ).run,
            )
            self._add("maintenance", MaintenanceLoop(closer).run)
            for name, factory in streams.tasks():
                self._add(name, factory)
            self._add("marks", streams.poll_marks)
        else:
            log.warning("tenant.no_adapters", owner_id=self.owner_id)

        self._add("parse", self._parse_worker.run)
        self._add("outbox", self._dispatcher.run)

        if self._can_start_listener(snapshot):
            assert snapshot is not None
            self._start_listener(snapshot)

        self._started = True
        log.info(
            "tenant.started",
            owner_id=self.owner_id,
            accounts=len(pool),
            telegram=bool(self.listener),
        )

    def _can_start_listener(self, session: SessionSnapshot | None) -> bool:
        return (
            session is not None
            and session.status is TelegramSessionStatus.CONNECTED
            and self.settings.sst_master_key is not None
            and self.settings.telegram_api_id is not None
            and self.settings.telegram_api_hash is not None
        )

    async def refresh_listener(self) -> bool:
        """Start the tenant listener if the session connected after startup.

        A user can connect Telegram after their tenant runtime was admitted.
        The runtime used to read the session only once, at ``start()``, so the
        Mini App showed a connected phone while ``/dialogs`` answered
        ``telegram_not_running``. Start it here and wait until the client has
        loaded the watched set, so the next channel-picker request can answer.
        """
        if self.listener is not None and self.listener.ready.is_set():
            return True
        async with self.uow.read_only() as uow:
            session = await uow.telegram.current()
            snapshot = (
                SessionSnapshot(
                    id=int(session.id),
                    session_ct=bytes(session.session_ct),
                    key_version=int(session.key_version),
                    status=session.status,
                )
                if session is not None
                else None
            )
        if not self._can_start_listener(snapshot):
            return False
        assert snapshot is not None
        if self.listener is None:
            self._start_listener(snapshot)
        listener = self.listener
        if listener is None:
            return False
        try:
            await asyncio.wait_for(listener.ready.wait(), timeout=15)
        except TimeoutError:
            self.last_error = "the Telegram listener did not become ready"
            return False
        return True

    def _start_listener(self, session: SessionSnapshot) -> None:
        try:
            box = SecretBox.from_settings_value(self.settings.sst_master_key.get_secret_value())  # type: ignore[union-attr]
            session_string = box.decrypt_telegram_session(
                session.session_ct,
                owner_id=self.owner_id,
                session_id=session.id,
                key_version=session.key_version,
            )
        except Exception as exc:
            self.last_error = f"telegram session could not be decrypted: {exc}"
            log.error("tenant.telegram_decrypt_failed", owner_id=self.owner_id)
            return
        listener = TelethonListener(
            self.settings,
            self.uow,
            self._inbox,
            session_string=session_string,
        )
        self.listener = listener
        self._add("telegram", listener.run)

    async def stop(self) -> None:
        self._stop.set()
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        await self.lifecycle.drain(deadline_seconds=10.0)
        if self._pool is not None:
            await self._pool.close()
        self.listener = None
        log.info("tenant.stopped", owner_id=self.owner_id)

    @property
    def is_running(self) -> bool:
        return bool(self._tasks) and not self._stop.is_set()

    def listener_for(self) -> TelethonListener | None:
        return self.listener

    def closer_for(self) -> Closer | None:
        return self.closer

    def executor_for(self) -> Executor | None:
        return self.executor

    # ---------------------------------------------------------------- components

    @property
    def _parse_worker(self) -> ParseWorker:
        if self._parse is None:
            provider, fallback = self._build_llm()
            budget = DatabaseBudget(self.uow, daily_limit=self.settings.llm.daily_call_limit)
            chain = self._build_chain(provider, budget)
            self._parse = ParseWorker(
                self.uow,
                self._inbox,
                provider=chain,
                fallback=fallback,
                budget=budget,
                outbound=self._tradeable,
                hub=self.hub,
            )
        return self._parse

    @property
    def _dispatcher(self) -> OutboxDispatcher:
        if self._outbox is None:
            transport: Transport
            if self.bot is not None:
                transport = TelegramTransport(
                    self.bot,
                    self._owner_chat_id,
                    markup_for=_markup,
                )
            else:
                transport = NullTransport("no bot token")
            self._outbox = OutboxDispatcher(
                self.uow,
                self.renderer,
                {
                    NotificationTransport.TELEGRAM: transport,
                    NotificationTransport.WEBSOCKET: WebsocketTransport(self.hub),
                },
                screens=self.hub,
            )
        return self._outbox

    @property
    def _owner_chat_id(self) -> int:
        return self._chat_id

    def set_chat_id(self, chat_id: int) -> None:
        self._chat_id = chat_id

    # ------------------------------------------------------------------- llm

    def _build_llm(self) -> tuple[LLMProvider | None, LLMProvider | None]:
        try:
            primary = build_provider(self.settings)
        except Exception as exc:
            log.error("tenant.llm_unconfigured", owner_id=self.owner_id, error=str(exc))
            return None, None
        fallback = build_fallback(self.settings)
        return primary, fallback

    def _build_chain(
        self, configured: LLMProvider | None, budget: DatabaseBudget
    ) -> LLMProvider | None:
        if self.settings.sst_master_key is None:
            return configured
        try:
            return ProviderChain(
                self.uow,
                self.settings,
                SecretBox.from_settings_value(self.settings.sst_master_key.get_secret_value()),
                default=configured if isinstance(configured, OpenAICompatProvider) else None,
                on_extra_attempt=budget.consume,
            )
        except Exception as exc:  # pragma: no cover
            log.error("tenant.llm_chain_unavailable", owner_id=self.owner_id, error=str(exc))
            return configured

    # ------------------------------------------------------------------ tasks

    def _add(self, name: str, factory: object) -> None:
        task = asyncio.create_task(
            self._supervise(name, factory),
            name=f"tenant:{self.owner_id}:{name}",
        )
        self._tasks.append(task)

    async def _supervise(self, name: str, factory: object) -> None:
        backoff = 1.0
        failures = 0
        while not self._stop.is_set():
            try:
                await factory()  # type: ignore[operator]
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                failures += 1
                self.last_error = f"{name}: {type(exc).__name__}"
                log.exception(
                    "tenant.task_failed",
                    owner_id=self.owner_id,
                    task=name,
                    failures=failures,
                )
                if failures >= 10:
                    self.failed = True
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, BACKOFF_MAX_SECONDS)


def _markup(
    kind: NotificationKind, payload: dict, language: Language
) -> InlineKeyboardMarkup | None:
    # Imported lazily so the runtime does not import aiogram until a bot exists.
    from src.bot import keyboards

    return keyboards.for_notification(kind, payload, language)
