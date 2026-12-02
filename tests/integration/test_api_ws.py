"""``/api/v1/ws`` -- who gets in, and what a reconnect is told.

Synchronous tests, using Starlette's ``TestClient``. That is the only client in
this stack that speaks the WebSocket side of ASGI, and driving it from an async
test would block the test's own loop -- the mistake blockbuster exists to catch.
Nothing here needs a database, so a sync test costs nothing.

The property that matters most is the one about gaps: a client must be able to
tell the difference between "you missed nothing", "here is what you missed" and
"your gap is too old, go and refetch". Two of those are easy and the third is
what stops a filled take-profit from vanishing off a screen quietly.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from src.api.hub import Hub
from src.api.routers.ws import _serve
from src.security import jwt as tokens
from tests.support.api import JWT_SECRET, OWNER_TG, api_settings, build_app

pytestmark = pytest.mark.integration


def token_for(*, telegram_user_id: int = OWNER_TG, secret: str = JWT_SECRET) -> str:
    value, _claims = tokens.mint(
        owner_id=1, telegram_user_id=telegram_user_id, secret=secret, ttl_seconds=900
    )
    return value


@pytest.fixture
def app():
    """A fresh app per test: the hub carries state and these tests inspect it."""
    return build_app(api_settings())


class TestGettingIn:
    def test_a_token_in_the_first_frame_is_accepted(self, app) -> None:
        """Never in the URL. A query string is written to every access log,
        every proxy log and the browser's own history."""
        with TestClient(app).websocket_connect("/api/v1/ws") as socket:
            socket.send_json({"token": token_for()})
            hello = socket.receive_json()

        assert hello["type"] == "hello"
        assert hello["gap"] is False

    def test_silence_closes_the_socket(self, app) -> None:
        """An unauthenticated connection must not be something anyone can hold
        open. Nothing is subscribed until the token arrives."""
        with (
            pytest.raises(WebSocketDisconnect),
            TestClient(app).websocket_connect("/api/v1/ws") as socket,
        ):
            socket.send_json({"hello": "there"})
            socket.receive_json()

    def test_a_token_signed_with_another_secret_is_refused(self, app) -> None:
        with (
            pytest.raises(WebSocketDisconnect),
            TestClient(app).websocket_connect("/api/v1/ws") as socket,
        ):
            socket.send_json({"token": token_for(secret="a-different-secret-entirely")})
            socket.receive_json()

    def test_any_verified_user_gets_their_own_stream(self, app) -> None:
        """The signature is enough to open a stream; the tenant id comes from it."""
        with TestClient(app).websocket_connect("/api/v1/ws") as socket:
            socket.send_json({"token": token_for(telegram_user_id=999)})
            hello = socket.receive_json()

        assert hello["type"] == "hello"


class TestResuming:
    def test_a_reconnect_replays_exactly_what_was_missed(self, app) -> None:
        hub: Hub = app.state.hub
        for i in range(4):
            hub.publish("tp_hit", {"n": i})

        with TestClient(app).websocket_connect("/api/v1/ws") as socket:
            socket.send_json({"token": token_for(), "since_seq": 2})
            hello = socket.receive_json()
            replayed = [socket.receive_json() for _ in range(hello["replayed"])]

        assert hello["gap"] is False
        assert [frame["seq"] for frame in replayed] == [3, 4]
        assert [frame["data"]["n"] for frame in replayed] == [2, 3]

    def test_a_gap_too_old_to_replay_is_declared(self, app) -> None:
        """The client is told to refetch rather than handed a partial stream it
        would render as complete."""
        app.state.hub = Hub(buffer=2)
        for i in range(10):
            app.state.hub.publish("tp_hit", {"n": i})

        with TestClient(app).websocket_connect("/api/v1/ws") as socket:
            socket.send_json({"token": token_for(), "since_seq": 1})
            hello = socket.receive_json()

        assert hello["gap"] is True
        assert hello["seq"] == 10, "and it says where the stream is now"

    def test_a_first_connection_starts_clean(self, app) -> None:
        with TestClient(app).websocket_connect("/api/v1/ws") as socket:
            socket.send_json({"token": token_for()})
            hello = socket.receive_json()

        assert hello == {"type": "hello", "seq": 0, "gap": False, "replayed": 0}

    def test_a_nonsense_since_seq_is_treated_as_a_fresh_start(self, app) -> None:
        """A webview that lost its storage sends whatever it has. That must not
        be a way to make the server misbehave."""
        with TestClient(app).websocket_connect("/api/v1/ws") as socket:
            socket.send_json({"token": token_for(), "since_seq": "banana"})
            hello = socket.receive_json()

        assert hello["gap"] is False


class TestLiveDelivery:
    def test_an_event_published_while_connected_arrives(self, app) -> None:
        hub: Hub = app.state.hub

        with TestClient(app).websocket_connect("/api/v1/ws") as socket:
            socket.send_json({"token": token_for()})
            socket.receive_json()  # hello

            hub.publish("position.opened", {"trade_id": 42, "symbol": "BTC/USDT:USDT"})
            frame = socket.receive_json()

        assert frame["type"] == "position.opened"
        assert frame["seq"] == 1
        assert frame["data"]["trade_id"] == 42


class _Socket:
    """The two calls ``_serve`` makes, with the client's leaving in the test's hands."""

    def __init__(self) -> None:
        self.left = asyncio.Event()
        self.sent: list[dict[str, Any]] = []

    async def receive(self) -> dict[str, Any]:
        await self.left.wait()
        return {"type": "websocket.disconnect", "code": 1012}

    async def send_json(self, data: dict[str, Any]) -> None:
        self.sent.append(data)


class TestLeaving:
    async def test_a_closed_connection_ends_the_handler_at_once(self) -> None:
        """Not at the next ping, twenty-five seconds later.

        On a restart uvicorn closes every connection and waits for the handlers.
        One asleep in the event queue did not notice, so with a panel open each
        deploy of the client's VPS waited out the API's grace and logged a
        lifespan traceback.
        """
        hub = Hub()
        socket = _Socket()
        with hub.subscribe() as subscription:
            serving = asyncio.create_task(_serve(socket, hub, subscription))  # type: ignore[arg-type]
            await asyncio.sleep(0.05)
            assert not serving.done(), "an open connection goes on being served"

            socket.left.set()
            await asyncio.wait_for(serving, timeout=1.0)

        assert socket.sent == [], "and no ping was needed to notice"

    async def test_events_still_arrive_while_the_client_is_quiet(self) -> None:
        hub = Hub()
        socket = _Socket()
        with hub.subscribe() as subscription:
            serving = asyncio.create_task(_serve(socket, hub, subscription))  # type: ignore[arg-type]
            hub.publish("tp_hit", {"n": 1})
            await asyncio.sleep(0.05)
            socket.left.set()
            await asyncio.wait_for(serving, timeout=1.0)

        assert [frame["type"] for frame in socket.sent] == ["tp_hit"]
