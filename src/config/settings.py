"""Application settings.

One settings object, loaded once, passed down explicitly.  Nothing in this
codebase reads ``os.environ`` directly -- that is how the reference projects
ended up with a proxy that was configured in four places and applied in two.

Nested groups use a double-underscore delimiter, e.g. ``PROXY__URL``.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any, Literal

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Service = Literal["telegram", "exchanges", "llm", "monitoring"]


def _blank_means_unset(data: Any) -> Any:
    """Treat an empty environment variable as absent.

    ``.env.example`` ships every key with a blank value, so the very first thing
    a new checkout does is hand pydantic ``OWNER_TELEGRAM_ID=""``. Without this,
    that is a hard validation error on line one of the first run -- the field
    should simply fall back to its default and let the readiness check report it.
    """
    if isinstance(data, dict):
        return {
            key: value
            for key, value in data.items()
            if not (isinstance(value, str) and value.strip() == "")
        }
    return data


class _EnvModel(BaseModel):
    """Base for settings groups populated from the environment."""

    @model_validator(mode="before")
    @classmethod
    def _drop_blanks(cls, data: Any) -> Any:
        return _blank_means_unset(data)


class ProxySettings(_EnvModel):
    """Proxy configuration.

    One switch turns proxying off entirely (the VPS case).  Every client gets
    its proxy from :meth:`for_` -- there is no other source, and nothing in this
    codebase monkey-patches ``socket.socket`` or ``time.time`` to achieve it.
    """

    enabled: bool = True
    url: str | None = None
    telegram: str | None = None
    exchanges: str | None = None
    llm: str | None = None
    monitoring: str | None = None

    def for_(self, service: Service) -> str | None:
        """Return the proxy URL a given service should use, or ``None``."""
        if not self.enabled:
            return None
        override: str | None = getattr(self, service)
        return override or self.url or None


class MonitoringSettings(_EnvModel):
    """A dead-man's switch.

    The bot pings an external monitor (healthchecks.io or anything that takes a
    GET) while it is alive. When the pings stop -- an expired VPS, a crash, a
    network cut -- the *monitor's* infrastructure notices and raises the alert,
    which is the only check that survives the box itself going dark. The
    2026-10-16 outage was invisible until a human happened to look; the ping's
    absence speaks. Set interval at most a fifth of the monitor's period.
    """

    enabled: bool = False
    ping_url: str | None = None  # e.g. https://hc-ping.com/<uuid>
    timeout_seconds: float = 5.0


class DatabaseSettings(_EnvModel):
    url: str = "postgresql+asyncpg://sst:sst@localhost:5432/sst"
    echo: bool = False
    pool_size: int = 10
    max_overflow: int = 5
    pool_recycle: int = 3600
    pool_pre_ping: bool = True

    @field_validator("url")
    @classmethod
    def _require_async_driver(cls, v: str) -> str:
        if not v.startswith("postgresql+asyncpg://"):
            raise ValueError("DATABASE_URL must use the asyncpg driver: postgresql+asyncpg://...")
        return v


class LLMSettings(_EnvModel):
    """Which model reads the messages the regex packs could not.

    The provider is a *configuration* choice, never an assumption. The client
    warned that Gemini may simply not answer under sanctions -- and a proxy does
    not reliably fix that, because Google geo-checks the API key rather than only
    the connection, so the request can arrive and the key still be refused.

    Default is **Groq**, chosen by the client on 2026-08-23. It speaks the
    OpenAI wire protocol, which means it shares one implementation with every
    other OpenAI-compatible endpoint -- OpenRouter, DeepSeek, Together, a local
    Ollama -- and switching between them is an env var, not a code change.
    """

    provider: Literal["groq", "openrouter", "gemini", "openai_compat", "ollama"] = "groq"
    model: str = "openai/gpt-oss-120b"
    #: Tried once when the primary is rate-limited or unavailable. Never on a
    #: bad parse -- a second opinion from a smaller model is not a better one.
    fallback_model: str | None = "openai/gpt-oss-20b"
    #: A *different provider* to fall back to when the primary is unreachable.
    #:
    #: This exists because Groq refuses requests from sanctioned regions at the
    #: network edge: roughly one call in twelve returns 403 with
    #: "Access denied. Please check your network settings." A second model on
    #: the same provider does not help with that -- the block is on the address,
    #: not the model -- so the fallback has to be somewhere else entirely.
    fallback_provider: Literal["groq", "openrouter", "gemini", "openai_compat", "ollama", "none"] = (
        "openrouter"
    )
    fallback_provider_model: str | None = None
    timeout_seconds: float = 8.0
    #: How long a reasoning model may think before it answers, where the
    #: provider lets us say (Groq's ``gpt-oss``). Reasoning is most of what a
    #: call costs on the free tier's per-minute token budget.
    #: "low" was measured against "medium" on the hardest cases of the client's
    #: channels: the same answers, at 40% of the output tokens.
    reasoning_effort: Literal["low", "medium", "high"] | None = "low"
    #: A ceiling on spend and on blast radius, counted per calendar day.
    daily_call_limit: int = 1000


class TradingSettings(_EnvModel):
    """Safety rails that must not be reachable from the UI."""

    live_enabled: bool = False
    max_naked_ms: int = 2000
    reconcile_interval_seconds: int = 30

    # There is deliberately no setting here for an emulated stop, and the
    # absence is the point. A stop this process holds is only as good as this
    # process's uptime and its price feed; the client declined that in ADR-004
    # and restated it on 2026-08-25 -- nothing is to be simulated, and a feature
    # that cannot be built without simulation is not built. Every protective
    # order in this system is one the venue holds and would still honour with
    # the bot switched off.


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_nested_delimiter="__",
        extra="ignore",
        case_sensitive=False,
    )

    # -- app ---------------------------------------------------------------
    app_env: Literal["dev", "prod"] = "dev"
    app_debug: bool = True
    log_level: str = "INFO"
    log_format: Literal["console", "json"] = "console"
    timezone: str = "Asia/Tehran"

    # -- platform / tenancy ------------------------------------------------
    #: Bootstrap admins, comma-separated Telegram ids. A matching user is
    #: promoted at login once, and the promotion is audited.
    admin_telegram_ids: str = ""
    trial_days: int = 7
    max_active_tenants: int = 50
    telegram_max_sessions: int = 50
    tenant_start_grace_seconds: int = 900
    subscription_reaper_seconds: int = 60

    # -- owner (legacy compatibility) --------------------------------------
    #: No runtime gate uses this any more. It is kept so an existing single-owner
    #: deployment can be imported or run in compatibility mode by scripts.
    owner_telegram_id: int | None = None

    # -- telegram ----------------------------------------------------------
    telegram_bot_token: SecretStr | None = None
    telegram_bot_username: str | None = None
    telegram_api_id: int | None = None
    telegram_api_hash: SecretStr | None = None
    #: Only used by the single-owner compatibility path and the login script.
    #: In the multi-tenant system every user has an encrypted session row.
    telethon_session_string: SecretStr | None = None
    #: Echoed by Telegram in a header on every webhook request. Without it the
    #: webhook path is the only thing standing between a stranger and a kill
    #: switch, so the webhook is not registered at all when this is unset.
    telegram_webhook_secret: SecretStr | None = None

    # -- api ---------------------------------------------------------------
    api_host: str = "0.0.0.0"  # noqa: S104 - containerised; exposure is the compose port map
    api_port: int = 8080
    public_base_url: str = "http://localhost:8080"
    jwt_secret: SecretStr | None = None
    jwt_ttl_seconds: int = 900
    dev_vite_proxy: str | None = None

    # -- secrets -----------------------------------------------------------
    sst_master_key: SecretStr | None = None

    # -- mt5 hosted bridge -------------------------------------------------
    mt5_command_timeout_seconds: int = 30
    mt5_command_ttl_seconds: int = 120
    mt5_link_stale_seconds: int = 90
    mt5_poll_max_wait_seconds: int = 30
    #: The shared secret the Wine bridge host uses to claim and provision
    #: hosted terminals. Never given to a browser.
    bridge_token: SecretStr | None = None
    mt5_max_hosted_accounts: int = 20

    # -- llm ---------------------------------------------------------------
    groq_api_key: SecretStr | None = None
    openrouter_api_key: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    #: Only needed for ``provider="openai_compat"``; the named providers carry
    #: their own base URL.
    openai_compat_base_url: str | None = None
    openai_compat_api_key: SecretStr | None = None

    # -- observability -----------------------------------------------------
    sentry_dsn: str | None = None
    #: Off unless asked for. Tracing a trading loop costs money to answer a
    #: question nobody has yet.
    sentry_traces_sample_rate: float = 0.0
    metrics_enabled: bool = True
    #: Loopback, deliberately. The API origin is public -- a tunnel now, a real
    #: domain later -- and the scrape carries position counts, realized P&L,
    #: account labels and channel names. Binding here means they never leave the
    #: box unless somebody forwards the port on purpose.
    metrics_host: str = "127.0.0.1"
    metrics_port: int = 9090
    #: Event-loop lag that, sustained, means something synchronous is running on
    #: the loop and every safety coroutine is waiting behind it. Tunable because
    #: a small VPS is slower than a workstation, and a threshold that cries wolf
    #: is a threshold that gets ignored.
    loop_lag_alarm_seconds: float = 1.0

    # -- nested groups -----------------------------------------------------
    proxy: ProxySettings = Field(default_factory=ProxySettings)
    monitoring: MonitoringSettings = Field(default_factory=MonitoringSettings)
    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    trading: TradingSettings = Field(default_factory=TradingSettings)

    @model_validator(mode="before")
    @classmethod
    def _drop_blanks(cls, data: Any) -> Any:
        return _blank_means_unset(data)

    @property
    def is_prod(self) -> bool:
        return self.app_env == "prod"

    @property
    def admin_ids(self) -> frozenset[int]:
        """Parsed bootstrap admin ids. Bad entries are ignored, not fatal."""
        ids: set[int] = set()
        for part in self.admin_telegram_ids.split(","):
            part = part.strip()
            if part.isdigit():
                ids.add(int(part))
        return frozenset(ids)

    def is_bootstrap_admin(self, telegram_user_id: int) -> bool:
        return telegram_user_id in self.admin_ids

    def missing_for_full_boot(self) -> list[str]:
        """Env vars that are optional in Phase 0 but required to actually trade.

        Reported by the preflight check rather than raised at import time, so a
        half-configured checkout still boots far enough to tell you what is wrong.
        """
        required = {
            "TELEGRAM_BOT_TOKEN": self.telegram_bot_token,
            "TELEGRAM_API_ID": self.telegram_api_id,
            "TELEGRAM_API_HASH": self.telegram_api_hash,
            "JWT_SECRET": self.jwt_secret,
            "SST_MASTER_KEY": self.sst_master_key,
        }
        return [name for name, value in required.items() if not value]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings singleton (cached, so ``.env`` is read once)."""
    return Settings()
