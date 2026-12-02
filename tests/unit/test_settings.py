from __future__ import annotations

import pytest

from src.config.settings import ProxySettings, Settings

pytestmark = pytest.mark.unit


def test_disabled_proxy_returns_none_for_every_service() -> None:
    proxy = ProxySettings(enabled=False, url="socks5://127.0.0.1:10808")
    assert proxy.for_("telegram") is None
    assert proxy.for_("exchanges") is None
    assert proxy.for_("llm") is None


def test_services_fall_back_to_the_shared_url() -> None:
    proxy = ProxySettings(enabled=True, url="socks5://127.0.0.1:10808")
    assert proxy.for_("llm") == "socks5://127.0.0.1:10808"


def test_per_service_override_wins() -> None:
    proxy = ProxySettings(
        enabled=True,
        url="socks5://127.0.0.1:10808",
        exchanges="http://corp:3128",
    )
    assert proxy.for_("exchanges") == "http://corp:3128"
    assert proxy.for_("telegram") == "socks5://127.0.0.1:10808"


def test_database_url_must_use_the_async_driver() -> None:
    with pytest.raises(ValueError, match="asyncpg"):
        Settings(_env_file=None, database={"url": "postgresql://user@host/db"})


def test_live_trading_is_off_by_default() -> None:
    """A fresh checkout must never be able to spend money."""
    assert Settings(_env_file=None).trading.live_enabled is False


def test_blank_env_values_are_treated_as_unset() -> None:
    """Copying .env.example must not be an error.

    Every key in .env.example ships blank, so this is literally the first thing a
    new checkout does. An empty string reaching an `int | None` field used to be
    a hard validation failure on line one of the first run.
    """
    settings = Settings(
        _env_file=None,
        owner_telegram_id="",
        telegram_api_id="",
        telegram_bot_token="",
        gemini_api_key="",
        proxy={"enabled": "true", "url": "socks5://127.0.0.1:1080", "telegram": ""},
    )
    assert settings.owner_telegram_id is None
    assert settings.telegram_api_id is None
    assert settings.telegram_bot_token is None
    assert settings.proxy.telegram is None
    # ...and a blank still falls through to the shared URL rather than blocking it.
    assert settings.proxy.for_("telegram") == "socks5://127.0.0.1:1080"


def test_blank_value_falls_back_to_the_default_not_to_none() -> None:
    settings = Settings(_env_file=None, api_port="", log_level="", database={"pool_size": ""})
    assert settings.api_port == 8080
    assert settings.log_level == "INFO"
    assert settings.database.pool_size == 10


def test_env_example_is_a_valid_configuration(env_example_path) -> None:
    """The shipped example must actually load, or onboarding starts with a crash."""
    settings = Settings(_env_file=env_example_path)
    assert settings.app_env == "dev"
    # It is an example: it is expected to be incomplete, and to say so clearly.
    assert "SST_MASTER_KEY" in settings.missing_for_full_boot()
    # Single-owner configuration is no longer a boot requirement.
    assert "OWNER_TELEGRAM_ID" not in settings.missing_for_full_boot()


def test_logging_survives_persian_text_on_a_legacy_console() -> None:
    """A Windows console defaults to a legacy codepage; this app logs Persian.

    Without a UTF-8 log stream the first Persian channel title raises
    UnicodeEncodeError inside the logging handler, which loses the record and
    prints a traceback in its place. Reproduced here with a cp1256 stream.
    """
    import io
    import logging

    from src.config.logging import _utf8_stream

    raw = io.BytesIO()
    legacy = io.TextIOWrapper(raw, encoding="cp1256", errors="strict", write_through=True)

    handler = logging.StreamHandler(_utf8_stream(legacy))
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger = logging.getLogger("persian-console-test")
    logger.handlers = [handler]
    logger.setLevel(logging.INFO)
    logger.propagate = False

    logger.info("channel=%s", "محافظه‌کارانه")  # must not raise

    handler.flush()
    assert raw.getvalue(), "nothing was written"
