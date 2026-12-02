from __future__ import annotations

import pathlib

import pytest

from src.config.settings import Settings


@pytest.fixture(autouse=True, scope="session")
def _no_blocking_io():
    """Fail any test that performs blocking I/O inside the event loop.

    The reference projects blocked the loop on every exchange call and every LLM
    call; this makes that a test failure instead of a production incident.
    """
    from blockbuster import BlockBuster

    bb = BlockBuster()
    bb.activate()

    # Exemptions go *after* activate(): activate() arms every patched function,
    # so applying them first silently undoes them.
    #
    # All three are third-party call sites we do not control, and none is
    # blocking in a way that matters. Everything else stays armed -- in
    # particular, every read, write and socket call our own code could make.

    # These read state the process already holds; asyncpg and SQLAlchemy touch
    # them while building a connection.
    for name in ("os.getcwd", "os.path.abspath"):
        if name in bb.functions:
            bb.functions[name].deactivate()

    # asyncpg stats ~/.postgresql and the TLS material once per connection while
    # parsing the DSN. Narrowed to those exact functions rather than disabling
    # os.stat wholesale, so a blocking stat in our own code is still a failure --
    # which is how the per-request stat in the Mini App handler got caught.
    if "os.stat" in bb.functions:
        bb.functions["os.stat"].can_block_in(
            "asyncpg/connect_utils.py",
            {"_dot_postgresql_path", "_parse_connect_dsn_and_args"},
        )

    try:
        yield
    finally:
        bb.deactivate()


@pytest.fixture
def settings() -> Settings:
    """Settings built from explicit values only -- never the developer's .env."""
    return Settings(
        _env_file=None,
        app_env="dev",
        owner_telegram_id=1,
        telegram_bot_token="123:TEST",
        telegram_api_id=1,
        telegram_api_hash="hash",
        telethon_session_string="session",
        jwt_secret="jwt-secret",
        sst_master_key="master-key",
    )


@pytest.fixture(scope="session")
def repo_root() -> pathlib.Path:
    return pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def env_example_path(repo_root: pathlib.Path) -> pathlib.Path:
    path = repo_root / ".env.example"
    assert path.is_file(), ".env.example is missing"
    return path
