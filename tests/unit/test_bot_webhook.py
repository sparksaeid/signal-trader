"""The production path in: an HTTP endpoint that can stop trading.

Anyone who finds the URL can POST to it, so the secret Telegram echoes back is
the only thing between a stranger and the kill switch. These tests are about
that, and about the fact that the route has to survive being added to an app
that already answers every GET with the Mini App's index page.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from aiogram.types import Update
from fastapi import FastAPI

from src.bot.dispatcher import WEBHOOK_PATH, mount_webhook
from tests.support.telegram import OWNER_ID, WHEN, make_bot

pytestmark = pytest.mark.unit

SECRET = "a-secret-telegram-echoes-back"

UPDATE = {
    "update_id": 1,
    "message": {
        "message_id": 1,
        "date": int(WHEN.timestamp()),
        "chat": {"id": OWNER_ID, "type": "private"},
        "from": {"id": OWNER_ID, "is_bot": False, "first_name": "Owner"},
        "text": "/status",
    },
}


class SpyDispatcher:
    """Records what it was fed. The routing itself is tested elsewhere."""

    def __init__(self) -> None:
        self.fed: list[Update] = []

    async def feed_update(self, bot: Any, update: Update) -> None:
        self.fed.append(update)


@pytest.fixture
def wired() -> tuple[FastAPI, SpyDispatcher]:
    app = FastAPI()

    # The SPA fallback the real app registers, so this test proves the webhook
    # is still reachable underneath it.
    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa(full_path: str) -> str:
        return "index.html"

    dispatcher = SpyDispatcher()
    mount_webhook(app, make_bot(), dispatcher, secret=SECRET)  # type: ignore[arg-type]
    return app, dispatcher


async def post(app: FastAPI, *, secret: str | None) -> httpx.Response:
    headers = {} if secret is None else {"X-Telegram-Bot-Api-Secret-Token": secret}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.post(WEBHOOK_PATH, json=UPDATE, headers=headers)


async def test_an_update_with_the_right_secret_is_delivered(wired) -> None:
    app, dispatcher = wired

    response = await post(app, secret=SECRET)

    assert response.status_code == 200
    assert len(dispatcher.fed) == 1
    assert dispatcher.fed[0].message is not None
    assert dispatcher.fed[0].message.text == "/status"


async def test_the_wrong_secret_is_refused_without_a_reason(wired) -> None:
    app, dispatcher = wired

    response = await post(app, secret="not-it")

    assert response.status_code == 403
    assert response.content == b""
    assert dispatcher.fed == []


async def test_no_secret_at_all_is_refused(wired) -> None:
    app, dispatcher = wired

    assert (await post(app, secret=None)).status_code == 403
    assert dispatcher.fed == []


async def test_the_spa_fallback_does_not_swallow_the_webhook(wired) -> None:
    """The catch-all is a GET; Starlette keeps looking when the method differs."""
    app, dispatcher = wired

    assert (await post(app, secret=SECRET)).status_code == 200
    assert len(dispatcher.fed) == 1
