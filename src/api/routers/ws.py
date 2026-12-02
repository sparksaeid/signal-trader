"""``/api/v1/ws`` -- live updates, and the reconnect that makes them trustworthy.

**The token arrives in the first frame, never in the URL.** A browser cannot set
headers on a WebSocket handshake, so the usual workaround is ``?token=…`` -- and
a query string is written to every access log, every proxy log and the browser's
own history. This system's token is short-lived, but a credential in a log file
is a credential in a log file. So the socket is accepted, the first message must
be ``{"token": "..."}`` within a few seconds, and anything else closes it.

**Accepting before authenticating is deliberate and is not a hole.** The
handshake has to complete before a frame can be read at all; what follows is a
socket that can do nothing except present a token or be closed. Nothing is
subscribed, nothing is published to it, and a client that stays silent is
dropped on a timer.

**A gap is reported, never papered over.** On reconnect the client sends
``since_seq``; anything still in the hub's buffer is replayed, and if the gap
starts before the buffer does the client is told ``gap: true`` and refetches
through REST. A stale screen and a full refetch are both wrong answers, and
saying which one is needed is the whole point of the sequence number.
"""

from __future__ import annotations

import asyncio
import contextlib

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from src.api.hub import Hub, Subscription
from src.config.logging import get_logger
from src.config.settings import Settings
from src.security import jwt as tokens

log = get_logger(__name__)

router = APIRouter(tags=["live"])

#: How long a socket may stay silent before presenting a token. Long enough for
#: a phone on a slow network, short enough that an unauthenticated connection is
#: not a resource anybody can hold open.
HELLO_TIMEOUT_SECONDS = 10.0

#: Sent when nothing has happened for this long, so a proxy between us and the
#: phone does not decide the connection is idle and close it. Cloudflare's is
#: 100 seconds; this is comfortably inside it.
PING_SECONDS = 25.0

# Close codes. 1008 is "policy violation", which is what an unauthenticated or
# misbehaving client is; 1011 is ours going wrong.
CLOSE_UNAUTHENTICATED = 1008
CLOSE_INTERNAL = 1011
#: "Service restart": come back shortly.
CLOSE_RESTARTING = 1012


async def _hello(socket: WebSocket, settings: Settings) -> tuple[tokens.Claims, int] | None:
    """Read the first frame: the token, and where to resume from.

    Both, from one frame, because the replay has to happen before any live event
    is forwarded and there is no room for a second round trip in between.

    Returns ``None`` when the socket should be closed -- the caller does the
    closing, so one place decides how.
    """
    try:
        async with asyncio.timeout(HELLO_TIMEOUT_SECONDS):
            first = await socket.receive_json()
    except (TimeoutError, WebSocketDisconnect):
        return None
    except Exception:
        # Not JSON, or not a text frame. Either way it is not a hello.
        return None

    if not isinstance(first, dict):
        return None
    token = first.get("token")
    if not isinstance(token, str) or not token:
        return None

    secret = settings.jwt_secret
    if secret is None:
        log.error("ws.no_jwt_secret")
        return None
    try:
        claims = tokens.verify(token, secret=secret.get_secret_value())
    except tokens.TokenError as exc:
        log.info("ws.rejected", reason=exc.reason)
        return None

    raw = first.get("since_seq", 0)
    since_seq = raw if isinstance(raw, int) and raw >= 0 else 0
    return claims, since_seq


async def _catch_up(socket: WebSocket, hub: Hub, since_seq: int, owner_id: int) -> None:
    """Replay what this owner missed, or tell it the gap is too old.

    ``gap`` is the load-bearing field. A client that is handed a partial stream
    with no warning renders it as complete, which is how a filled take-profit
    goes unnoticed.
    """
    missed, gapped = hub.replay(since_seq, owner_id=owner_id)
    await socket.send_json(
        {
            "type": "hello",
            "seq": hub.seq_for(owner_id),
            "gap": gapped,
            "replayed": len(missed),
        }
    )
    for event in missed:
        await socket.send_json(event.as_frame())


async def _pump(socket: WebSocket, hub: Hub, subscription: Subscription) -> None:
    """Forward events until the socket goes away."""
    while True:
        try:
            async with asyncio.timeout(PING_SECONDS):
                event = await subscription.next()
        except TimeoutError:
            await socket.send_json({"type": "ping", "seq": hub.seq_for(subscription.owner_id)})
            continue

        if subscription.dropped:
            await socket.send_json(
                {"type": "gap", "dropped": subscription.dropped, "seq": event.seq}
            )
            subscription.dropped = 0
        await socket.send_json(event.as_frame())


async def _until_gone(socket: WebSocket) -> None:
    """Return when the other end has closed the connection, whoever closed it.

    The client sends nothing after its hello, so anything else it sends is read
    and ignored; what this is waiting for is the disconnect.
    """
    while True:
        message = await socket.receive()
        if message.get("type") == "websocket.disconnect":
            return


async def _serve(socket: WebSocket, hub: Hub, subscription: Subscription) -> None:
    """Forward events until either end goes away.

    **Waiting only for events could not see the socket close.** A handler asleep
    in the event queue noticed a closed connection at its next ping, up to
    twenty-five seconds later. On a restart uvicorn closes every connection and
    then waits for the handlers, so with a panel open each deploy waited out the
    API's grace, had the server cancelled anyway, and logged a lifespan
    traceback. Found on the client's VPS, 2026-09-14.
    """
    pump = asyncio.ensure_future(_pump(socket, hub, subscription))
    gone = asyncio.ensure_future(_until_gone(socket))
    try:
        done, _ = await asyncio.wait({pump, gone}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in (pump, gone):
            task.cancel()
        await asyncio.gather(pump, gone, return_exceptions=True)
    for task in done:
        task.result()  # a pump that failed -- a send into a closed socket -- raises here


@router.websocket("/ws")
async def live(socket: WebSocket) -> None:
    """One connection, for as long as it lasts."""
    settings: Settings = socket.app.state.settings
    hub: Hub | None = getattr(socket.app.state, "hub", None)

    await socket.accept()
    if hub is None:  # pragma: no cover - the composition root always attaches one
        await socket.close(code=CLOSE_INTERNAL, reason="no event hub")
        return

    greeting = await _hello(socket, settings)
    if greeting is None:
        # The client may already be gone -- a panel closed mid-handshake -- and
        # closing a socket nobody holds raised out of the handler as an
        # "Exception in ASGI application" traceback in the server log.
        with contextlib.suppress(WebSocketDisconnect, RuntimeError):
            await socket.close(code=CLOSE_UNAUTHENTICATED, reason="token required")
        return
    claims, since_seq = greeting

    factory = getattr(socket.app.state, "uow", None)
    owner_id = claims.owner_id
    if factory is None:
        # A test app or a script can run without a database. In production the
        # composition root always attaches the factory before the server starts.
        owner_id = 0
    else:
        try:
            async with factory.for_owner(claims.owner_id).read_only() as uow:
                owner = await uow.owners.get(claims.owner_id)
                usable = owner is not None and owner.is_usable
        except Exception:
            usable = False
        if not usable:
            with contextlib.suppress(WebSocketDisconnect, RuntimeError):
                await socket.close(code=CLOSE_UNAUTHENTICATED, reason="user not active")
            return

    subscription = hub.subscribe(owner_id=owner_id)
    # Logged, so a panel coming back after a restart can be seen coming back.
    log.info("ws.opened", owner_id=owner_id, since_seq=since_seq)
    with subscription:
        try:
            await _catch_up(socket, hub, since_seq, owner_id)
            await _serve(socket, hub, subscription)
            log.info("ws.closed", owner_id=claims.owner_id)
        except WebSocketDisconnect:
            log.info("ws.closed", owner_id=claims.owner_id)
        except asyncio.CancelledError:
            # The process is stopping -- a deploy. Every open panel's handler is
            # cancelled while it waits for an event, and letting that propagate
            # printed an "Exception in ASGI application" traceback per panel on
            # every release, and dropped the socket without a code. Saying 1012
            # ("service restart") lets the panel reconnect at once instead of
            # waiting to notice.
            with contextlib.suppress(Exception):
                await socket.close(code=CLOSE_RESTARTING, reason="server restarting")
            log.info("ws.closed_for_restart", owner_id=claims.owner_id)
        except Exception:
            log.exception("ws.failed", owner_id=claims.owner_id)
            with contextlib.suppress(Exception):
                await socket.close(code=CLOSE_INTERNAL)


__all__ = ["HELLO_TIMEOUT_SECONDS", "PING_SECONDS", "router"]
