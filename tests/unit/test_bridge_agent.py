"""The hosted agent must say when it has no room, not leave a link pending."""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

import bridge.agent as agent_module
from bridge.agent import Agent, ensure_autotrading_enabled

pytestmark = pytest.mark.unit


def _row(link_id: int, status: str = "pending") -> dict:
    return {
        "link_id": link_id,
        "label": f"link {link_id}",
        "login": 1000 + link_id,
        "server": "AronMarkets-Demo",
        "status": status,
        "wine_prefix": None,
    }


def _agent(monkeypatch, rows: list[dict], posts: list) -> Agent:
    monkeypatch.setenv("ST_CORE_URL", "http://core")
    monkeypatch.setenv("ST_BRIDGE_TOKEN", "secret")
    monkeypatch.setattr(agent_module, "_get", lambda *_args, **_kwargs: rows)
    monkeypatch.setattr(
        agent_module,
        "_post",
        lambda base, token, path, body: posts.append((path, body)),
    )
    # Starting Wine terminals is the one thing this test must not do.
    monkeypatch.setattr(Agent, "ensure_running", lambda self, account: None)
    monkeypatch.setattr(Agent, "report_if_changed", lambda self, account: None)
    return Agent()


def test_a_link_over_capacity_is_reported_once(monkeypatch) -> None:
    posts: list = []
    agent = _agent(monkeypatch, [_row(1), _row(2), _row(3)], posts)
    agent.max_accounts = 2

    agent.tick()

    assert set(agent.accounts) == {1, 2}
    assert posts == [
        (
            "/bridge/v1/accounts/3/status",
            {"status": "DEGRADED", "error": "host_capacity_reached"},
        )
    ]

    agent.tick()

    assert len(posts) == 1


def test_a_freed_slot_admits_the_refused_link(monkeypatch) -> None:
    posts: list = []
    agent = _agent(monkeypatch, [_row(1), _row(2), _row(3)], posts)
    agent.max_accounts = 2
    agent.tick()

    agent.max_accounts = 3
    agent.tick()

    assert set(agent.accounts) == {1, 2, 3}
    assert len(posts) == 1


def test_a_prefixed_terminal_starts_with_autotrading_enabled() -> None:
    """The template had no [Experts] section, so every new account rejected
    orders with retcode 10027 AutoTrading disabled by client."""
    with tempfile.TemporaryDirectory() as raw:
        prefix = Path(raw)
        config = prefix / "drive_c" / "Program Files" / "MetaTrader 5" / "Config"
        config.mkdir(parents=True)
        path = config / "common.ini"
        path.write_bytes("[Common]\r\nLogin=111344\r\nServer=AronMarkets-MT5\r\n".encode("utf-16"))

        ensure_autotrading_enabled(prefix)

        text = path.read_bytes().decode("utf-16")
        assert "[Experts]" in text
        assert "Enabled=1" in text
        assert "AllowDllImport=1" in text
        assert "Login=111344" in text


def test_an_existing_disabled_experts_section_is_enabled() -> None:
    with tempfile.TemporaryDirectory() as raw:
        prefix = Path(raw)
        config = prefix / "drive_c" / "Program Files" / "MetaTrader 5" / "Config"
        config.mkdir(parents=True)
        path = config / "common.ini"
        path.write_bytes(
            "[Experts]\r\nAllowDllImport=1\r\nEnabled=0\r\n[Notification]\r\nTrade=1\r\n".encode(
                "utf-16"
            )
        )

        ensure_autotrading_enabled(prefix)

        text = path.read_bytes().decode("utf-16")
        assert "Enabled=1" in text
        assert "Enabled=0" not in text
        assert "Trade=1" in text
