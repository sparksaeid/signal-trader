"""The multi-tenant composition root.

One process hosts the API, the bot (as a notification sender and Mini App menu),
the tenant supervisor and the subscription reaper. Each tenant's trading work runs
in a ``TenantRuntime`` with its own bound unit of work, adapters and workers.
"""

from __future__ import annotations

import asyncio
import contextlib
import signal
from typing import Any

import uvicorn
from aiogram import Bot
from aiogram.types import MenuButtonWebApp, WebAppInfo

from src import __version__
from src.api.app import create_app
from src.api.hub import Hub
from src.billing.service import ensure_plans
from src.bot.platform import build_platform_dispatcher, run_polling
from src.config.logging import configure_logging, get_logger
from src.config.settings import Settings, get_settings
from src.db.uow import UnitOfWorkFactory
from src.ingestion.login import TelegramLoginManager
from src.notifications.render import Renderer
from src.observability import metrics, sentry
from src.observability.loop import LoopLagMonitor
from src.runtime.db import open_database
from src.runtime.dns import install_system_resolver
from src.runtime.subscriptions import SubscriptionReaper
from src.runtime.supervisor import Supervisor
from src.runtime.tenants import TenantSupervisor
from src.security.scrub import register_secret
from src.trading.marks import Marks

log = get_logger(__name__)


class PlatformApplication:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.api = create_app(settings)
        self.hub: Hub = self.api.state.hub
        self.marks = Marks()
        self.renderer = Renderer.load(timezone=settings.timezone)
        self.supervisor = Supervisor()
        self._server: uvicorn.Server | None = None
        self._bot: Bot | None = None
        self._uow: UnitOfWorkFactory | None = None
        self._exit_stack = contextlib.AsyncExitStack()
        self._shutdown = asyncio.Event()
        self.telegram_login = TelegramLoginManager(settings)
        self.api.state.telegram_login = self.telegram_login
        self.api.state.marks = self.marks
        self._tenants: TenantSupervisor | None = None

    @classmethod
    def build(cls, settings: Settings | None = None) -> PlatformApplication:
        settings = settings or get_settings()
        configure_logging(settings)
        _register_secrets(settings)
        sentry.install(settings, version=__version__)
        metrics.describe_build(version=__version__, environment=settings.app_env)
        return cls(settings)

    async def run(self) -> None:
        missing = self.settings.missing_for_full_boot()
        if missing:
            log.warning("app.config_incomplete", missing_env=missing)
        install_system_resolver()

        async with open_database(self.settings, bind_owner=False) as (_engine, factory):
            self._uow = factory
            self.api.state.uow = factory
            async with factory.unscoped() as uow:
                await ensure_plans(uow)

            self._bot = await self._build_bot()
            if self._bot is not None:
                bot_dispatcher = build_platform_dispatcher(
                    settings=self.settings,
                    root_factory=factory,
                    renderer=self.renderer,
                )
                secret = self.settings.telegram_webhook_secret
                if secret is not None and self.settings.public_base_url.startswith("https://"):
                    from src.bot.dispatcher import mount_webhook, register_webhook

                    mount_webhook(
                        self.api, self._bot, bot_dispatcher, secret=secret.get_secret_value()
                    )
                    await register_webhook(
                        self._bot,
                        base_url=self.settings.public_base_url,
                        secret=secret.get_secret_value(),
                    )
                else:
                    bot = self._bot
                    self.supervisor.add(
                        "bot", lambda: run_polling(bot, bot_dispatcher), critical=False
                    )
            tenants = TenantSupervisor(
                settings=self.settings,
                root_factory=factory,
                hub=self.hub,
                marks=self.marks,
                renderer=self.renderer,
                bot=self._bot,
            )
            self._tenants = tenants
            self.api.state.tenant_supervisor = tenants

            self.supervisor.add("api_server", self._run_api, critical=False)
            self.supervisor.add(
                "loop_monitor",
                LoopLagMonitor(
                    alarm_seconds=self.settings.loop_lag_alarm_seconds,
                    notify=self._loop_stalled,
                ).run,
                critical=False,
            )
            self.supervisor.add("tenants", tenants.run, critical=False)
            self.supervisor.add(
                "subscriptions",
                SubscriptionReaper(
                    settings=self.settings,
                    root_factory=factory,
                    wake=tenants,
                ).run,
                critical=False,
            )
            if self._bot is not None:
                self.supervisor.add("bot_menu", self._bot_menu_loop, critical=False)

            self._install_signal_handlers()
            self._start_metrics()
            try:
                await self.supervisor.run(self._shutdown)
            finally:
                await tenants.stop()
                await self.telegram_login.close()
                if self._bot is not None:
                    with contextlib.suppress(Exception):
                        await self._bot.session.close()
                metrics.stop_metrics_server()
                log.info("app.stopped")

    async def _build_bot(self) -> Bot | None:
        if self.settings.telegram_bot_token is None:
            log.warning("bot.disabled", reason="TELEGRAM_BOT_TOKEN is not set")
            return None
        from src.bot.dispatcher import build_bot

        return build_bot(self.settings)

    async def _bot_menu_loop(self) -> None:
        """Set the Mini App menu button once the public origin is usable."""
        base = self.settings.public_base_url.rstrip("/")
        if self._bot is None:
            return
        if not base.startswith("https://"):
            log.warning("bot.menu_skipped", reason="PUBLIC_BASE_URL is not https")
            return
        await asyncio.sleep(2.0)
        try:
            await self._bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(text="Dashboard", web_app=WebAppInfo(url=f"{base}/"))
            )
            log.info("bot.menu_set", url=base)
        except Exception as exc:
            log.warning("bot.menu_failed", error=str(exc))

    async def _run_api(self) -> None:
        config = uvicorn.Config(
            self.api,
            host=self.settings.api_host,
            port=self.settings.api_port,
            log_config=None,
            access_log=False,
            lifespan="on",
        )
        self._server = uvicorn.Server(config)
        log.info("api.listening", host=config.host, port=config.port)
        await _serve_gracefully(self._server)

    def _install_signal_handlers(self) -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self._signal, sig.name)
            except NotImplementedError:
                signal.signal(sig, lambda *_a, _s=sig.name: self._signal(_s))

    def _signal(self, name: str) -> None:
        log.info("shutdown.requested", reason=name)
        self._shutdown.set()
        if self._server is not None:
            self._server.should_exit = True
        if self._tenants is not None:
            self._tenants.wake()

    def _start_metrics(self) -> None:
        if self.settings.metrics_enabled:
            metrics.start_metrics_server(
                host=self.settings.metrics_host, port=self.settings.metrics_port
            )

    async def _loop_stalled(self, lag: float, samples: int) -> None:
        log.error("loop.stalled", lag_seconds=lag, samples=samples)


async def _serve_gracefully(server: Any, *, grace_seconds: float = 10.0) -> None:
    serving = asyncio.ensure_future(server.serve())
    try:
        await asyncio.shield(serving)
    except asyncio.CancelledError:
        server.should_exit = True
        with contextlib.suppress(Exception, asyncio.CancelledError):
            await asyncio.wait_for(serving, timeout=grace_seconds)
        raise


def _register_secrets(settings: Settings) -> None:
    values: list[Any] = [
        settings.telegram_bot_token,
        settings.telegram_webhook_secret,
        settings.telegram_api_hash,
        settings.telethon_session_string,
        settings.jwt_secret,
        settings.sst_master_key,
        settings.bridge_token,
        settings.groq_api_key,
        settings.openrouter_api_key,
        settings.gemini_api_key,
        settings.openai_compat_api_key,
    ]
    for value in values:
        if value is not None:
            register_secret(value.get_secret_value())
    register_secret(settings.database.url)
