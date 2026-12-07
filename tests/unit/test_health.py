from __future__ import annotations

import tempfile
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from src.api.app import create_app
from src.config.settings import Settings

pytestmark = pytest.mark.unit


@pytest.fixture
def app(settings: Settings):
    """Built in a sync fixture on purpose: create_app touches the filesystem."""
    return create_app(settings)


@pytest.fixture
def incomplete_app():
    return create_app(Settings(_env_file=None, app_env="dev"))


def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def test_the_openapi_version_is_the_package_version(app) -> None:
    """The document said 1.0.0 through two releases because it was typed twice."""
    from src import __version__

    assert app.version == __version__


async def test_health_is_ok(app) -> None:
    async with _client(app) as client:
        resp = await client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["env"] == "dev"


async def test_health_is_also_mounted_under_api_v1(app) -> None:
    async with _client(app) as client:
        assert (await client.get("/api/v1/health")).status_code == 200


async def test_ready_reports_503_and_names_the_missing_variables(incomplete_app) -> None:
    async with _client(incomplete_app) as client:
        resp = await client.get("/health/ready")
    assert resp.status_code == 503
    missing = resp.json()["checks"]["config"]["missing_env"]
    assert "TELEGRAM_BOT_TOKEN" in missing
    assert "SST_MASTER_KEY" in missing


async def test_complete_config_is_not_enough_without_a_database(app) -> None:
    """This used to pass with no database anywhere, and that was the bug.

    The check answered from a string -- ``not wired until phase 1`` -- three
    phases after it was wired, so an application that could not reach PostgreSQL
    reported itself ready. Readiness is "can it do its job", and it cannot.
    """
    async with _client(app) as client:
        resp = await client.get("/health/ready")

    assert resp.status_code == 503
    checks = resp.json()["checks"]
    assert checks["config"]["ok"] is True, "config really is complete"
    assert checks["database"]["ok"] is False
    assert checks["database"]["detail"] == "not opened yet"


async def test_a_database_that_answers_makes_it_ready(app) -> None:
    """The probe is a round trip, not an attribute check: a pool that exists
    and cannot connect is the exact state it is for."""

    class Session:
        async def execute(self, _stmt):
            return None

    class Uow:
        session = Session()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        accounts = None

    class Factory:
        def read_only(self):
            return Uow()

        read_unscoped = read_only

    app.state.uow = Factory()
    try:
        async with _client(app) as client:
            resp = await client.get("/health/ready")
    finally:
        del app.state.uow

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ready"
    assert body["checks"]["database"]["ok"] is True


async def test_a_broken_database_never_puts_the_dsn_in_the_response(app) -> None:
    """The connection error carries the DSN, and the DSN carries a password.

    This response does not pass through the log scrubber, so only the exception
    *type* is allowed across the wire.
    """
    secret = "postgresql+asyncpg://sst:hunter2@db:5432/sst"

    class Factory:
        def read_only(self):
            raise OSError(f"could not connect to {secret}")

        read_unscoped = read_only

    app.state.uow = Factory()
    try:
        async with _client(app) as client:
            resp = await client.get("/health/ready")
    finally:
        del app.state.uow

    assert resp.status_code == 503
    assert "hunter2" not in resp.text
    assert resp.json()["checks"]["database"]["detail"] == "OSError"


async def test_unknown_path_serves_the_miniapp_shell(app) -> None:
    """The SPA catch-all must not shadow the API."""
    async with _client(app) as client:
        resp = await client.get("/positions")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]


# These fixtures are deliberately synchronous. create_app() and TemporaryDirectory()
# both touch the filesystem; doing that inside an async test is blocking I/O on
# the event loop, which blockbuster rejects -- rightly, since the application
# must not do it either. Building the app at startup, in sync code, is the whole
# point.
@pytest.fixture
def app_with_bundle(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[FastAPI]:
    from src.api import app as app_module

    with tempfile.TemporaryDirectory() as tmp:
        static = Path(tmp)
        (static / "index.html").write_text("<!doctype html><title>x</title>", encoding="utf-8")
        monkeypatch.setattr(app_module, "STATIC_DIR", static)
        yield create_app(settings)


@pytest.fixture
def app_without_bundle(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[FastAPI]:
    from src.api import app as app_module

    with tempfile.TemporaryDirectory() as tmp:
        monkeypatch.setattr(app_module, "STATIC_DIR", Path(tmp))
        yield create_app(settings)


async def test_built_bundle_is_served_with_no_store(app_with_bundle: FastAPI) -> None:
    """index.html must never be cached: a stale one points at deleted assets."""
    async with _client(app_with_bundle) as client:
        resp = await client.get("/positions")

    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"
    assert "text/html" in resp.headers["content-type"]


async def test_placeholder_is_served_when_the_bundle_is_missing(
    app_without_bundle: FastAPI,
) -> None:
    async with _client(app_without_bundle) as client:
        resp = await client.get("/")

    assert resp.status_code == 200
    assert "Mini App not built" in resp.text


# ---------------------------------------------------------------------------
# The model, which nothing reported until a deployment ran without one
# ---------------------------------------------------------------------------


async def test_a_box_with_no_model_says_so(incomplete_app) -> None:
    """The outage this row exists for.

    No LLM key is in ``missing_for_full_boot`` -- only the Telegram, JWT and
    master-key ones are -- so a box deployed without ``GROQ_API_KEY`` boots
    clean and reports ready while refusing every single message with
    ``no_model``. That refusal is labelled ``ParserKind.REGEX``, because the
    model never ran, so the only thing the owner could see was the word
    "Pattern" on every card and a chart complaining about geometry.
    """
    async with _client(incomplete_app) as client:
        checks = (await client.get("/health/ready")).json()["checks"]

    assert checks["models"]["ok"] is False
    assert checks["models"]["configured_fallback"] is False


@pytest.fixture
def app_with_a_configured_model(settings: Settings):
    """Sync, like the `app` fixture above and for the same reason: `create_app`
    stats the bundle directory, and blockbuster is right to refuse that inside a
    coroutine.

    The key goes on the settings object rather than into the environment: these
    are read once when `Settings` is constructed, so a `monkeypatch.setenv`
    after the fact changes nothing and the test passes or fails on whatever the
    developer happens to have in their own `.env`.
    """
    from pydantic import SecretStr

    return create_app(
        settings.model_copy(
            update={
                "llm": settings.llm.model_copy(update={"provider": "groq"}),
                "groq_api_key": SecretStr("gsk-not-a-real-key"),
            }
        )
    )


async def test_a_configured_provider_counts_even_with_no_rows(app_with_a_configured_model) -> None:
    """An empty ``llm_provider`` table is the state of every fresh install, and
    the configured provider is what reads messages until somebody opens the
    Models screen. Reporting that as "no model" would be a red cross on a box
    that is working."""
    async with _client(app_with_a_configured_model) as client:
        checks = (await client.get("/health/ready")).json()["checks"]

    assert checks["models"]["ok"] is True
    assert checks["models"]["configured_fallback"] is True


async def test_a_missing_model_does_not_take_the_process_down(app) -> None:
    """Reported, and not a reason to be unready -- the same terms as an
    unhealthy venue. With no model nothing new is read, but every open position
    still needs its stop watched, and a supervisor restarting the process for it
    would stop the one job that cannot wait."""
    async with _client(app) as client:
        body = (await client.get("/health/ready")).json()

    # Whatever the model row says here, readiness is decided by config and the
    # database. This asserts the wiring, not the environment's keys.
    assert "models" in body["checks"]
    assert set(body["checks"]["models"]) == {"ok", "owner_models", "configured_fallback"}
