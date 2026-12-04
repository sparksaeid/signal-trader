"""Supervises one tenant runtime per admitted user.

Admission is a live subscription plus an active user. A tenant that loses its
subscription is stopped; its open protected positions stay with the venue and the
closer/reconciler are still reachable through the API only when the runtime is
running. That is why an expired user keeps a short grace before the runtime is
stopped: the operator can still see and close what is open.

The supervisor is intentionally a reconciler, not an event bus: it re-reads the
database every cycle, so a restart or a missed wake-up cannot leave a tenant
running forever or never started.
"""

from __future__ import annotations

import asyncio
import contextlib

from aiogram import Bot

from src.api.hub import Hub
from src.config.logging import get_logger
from src.config.settings import Settings
from src.db.uow import UnitOfWorkFactory
from src.notifications.render import Renderer
from src.runtime.tenant import TenantRuntime
from src.trading.marks import Marks

log = get_logger(__name__)

RECONCILE_SECONDS = 15.0


class TenantSupervisor:
    def __init__(
        self,
        *,
        settings: Settings,
        root_factory: UnitOfWorkFactory,
        hub: Hub,
        marks: Marks,
        renderer: Renderer,
        bot: Bot | None,
    ) -> None:
        self._settings = settings
        self._root = root_factory
        self._hub = hub
        self._marks = marks
        self._renderer = renderer
        self._bot = bot
        self._runtimes: dict[int, TenantRuntime] = {}
        self._wake = asyncio.Event()
        self._stop = asyncio.Event()

    async def run(self) -> None:
        while not self._stop.is_set():
            try:
                await self.reconcile()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("tenants.reconcile_failed")
            try:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), timeout=RECONCILE_SECONDS)
            finally:
                self._wake.clear()

    async def reconcile(self) -> None:
        limit = self._settings.max_active_tenants
        async with self._root.unscoped() as uow:
            wanted = set(await uow.billing_admin.list_active_owner_ids(limit=limit))

        for owner_id in list(self._runtimes):
            if owner_id not in wanted:
                await self._stop_one(owner_id, reason="no longer admitted")

        # A Telegram session can connect after its tenant was admitted. The
        # runtime reads the session at start only, so reconcile is the second
        # place that notices a now-usable session.
        for owner_id in wanted:
            runtime = self._runtimes.get(owner_id)
            if runtime is not None and runtime.listener_for() is None:
                await runtime.refresh_listener()

        for owner_id in sorted(wanted):
            if owner_id in self._runtimes:
                continue
            if len(self._runtimes) >= limit:
                log.warning("tenants.capacity", limit=limit)
                break
            await self._start_one(owner_id)

    async def _start_one(self, owner_id: int) -> None:
        runtime = TenantRuntime(
            settings=self._settings,
            root_factory=self._root,
            owner_id=owner_id,
            hub=self._hub,
            marks=self._marks,
            renderer=self._renderer,
            bot=self._bot,
        )
        try:
            await runtime.start()
        except Exception as exc:
            log.warning("tenants.start_failed", owner_id=owner_id, error=str(exc))
            await runtime.stop()
            return
        self._runtimes[owner_id] = runtime

    async def _stop_one(self, owner_id: int, *, reason: str) -> None:
        runtime = self._runtimes.pop(owner_id, None)
        if runtime is None:
            return
        log.info("tenants.stopping", owner_id=owner_id, reason=reason)
        await runtime.stop()

    async def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        for owner_id in list(self._runtimes):
            await self._stop_one(owner_id, reason="process shutdown")

    def wake(self) -> None:
        self._wake.set()

    # ---------------------------------------------------------------- lookups

    async def refresh_listener(self, owner_id: int) -> bool:
        """Start (or wait for) one tenant's Telegram listener.

        Called after a Telegram login and by the periodic reconcile, so a
        session connected mid-flight does not leave the channel picker blind.
        """
        runtime = self._runtimes.get(owner_id)
        if runtime is None:
            self._wake.set()
            return False
        return await runtime.refresh_listener()

    def listener_for(self, owner_id: int) -> object | None:
        runtime = self._runtimes.get(owner_id)
        return runtime.listener_for() if runtime is not None else None

    def closer_for(self, owner_id: int) -> object | None:
        runtime = self._runtimes.get(owner_id)
        return runtime.closer_for() if runtime is not None else None

    def executor_for(self, owner_id: int) -> object | None:
        runtime = self._runtimes.get(owner_id)
        return runtime.executor_for() if runtime is not None else None

    def status(self) -> list[dict[str, object]]:
        return [
            {
                "owner_id": owner_id,
                "running": runtime.is_running,
                "failed": runtime.failed,
                "last_error": runtime.last_error,
            }
            for owner_id, runtime in sorted(self._runtimes.items())
        ]

    @property
    def count(self) -> int:
        return len(self._runtimes)
