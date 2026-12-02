"""The signal path a Windows service stop has to travel.

Everything safe about shutting this system down hangs off one thing: the process
being *asked* to stop rather than killed. ``Lifecycle.drain`` gives an in-flight
``createOrder`` twenty seconds to finish, and skipping it means the venue can
fill an order while the process is gone -- an untracked live position, which is
the worst state this codebase can produce.

On Linux that ask is ``SIGTERM`` and it is unremarkable. On Windows there is no
``SIGTERM`` to deliver: a service is stopped with ``SERVICE_CONTROL_STOP``, and
whether that becomes a signal or a ``TerminateProcess`` is decided entirely by
the service wrapper. ``deploy/windows/install.ps1`` configures NSSM to send a
real console Ctrl+C and wait thirty seconds, which is longer than the drain
deadline on purpose.

That configuration is only worth anything if this side is listening, and this
side takes a *different code path* on Windows: ``loop.add_signal_handler``
raises ``NotImplementedError`` there, and the fallback registers a plain
``signal.signal`` handler instead. These tests are about that fallback -- the
half of the contract that lives in the repository.

What they cannot prove is the delivery itself; only the box can, which is why
the runbook asks for one manual ``Stop-Service`` and says what the log must say.
"""

from __future__ import annotations

import asyncio
import signal

import pytest

from src.config.settings import Settings
from src.runtime.application import Application, serve_gracefully

pytestmark = pytest.mark.unit


@pytest.fixture
def app(settings: Settings) -> Application:
    """Built, not run. ``build`` is sync and touches only the filesystem."""
    return Application.build(settings)


def _restore(saved: dict[int, object]) -> None:
    for number, handler in saved.items():
        signal.signal(number, handler)  # type: ignore[arg-type]


async def test_the_fallback_handler_requests_shutdown(app: Application) -> None:
    """The Windows path, forced.

    ``add_signal_handler`` is patched to raise the way it does on Windows, so
    this exercises the ``signal.signal`` branch on every platform rather than
    only on the one that happens to be running the suite.
    """
    loop = asyncio.get_running_loop()
    saved = {int(signal.SIGINT): signal.getsignal(signal.SIGINT)}

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise NotImplementedError("Windows does not support add_signal_handler")

    original = loop.add_signal_handler
    loop.add_signal_handler = refuse  # type: ignore[method-assign]
    try:
        app._install_signal_handlers()
        handler = signal.getsignal(signal.SIGINT)
        assert callable(handler), "nothing registered -- a stop would be a kill"

        assert not app.lifecycle.shutting_down
        handler(signal.SIGINT, None)  # what a console Ctrl+C delivers
        assert app.lifecycle.shutting_down, (
            "Ctrl+C must reach the lifecycle, or the drain never runs and an "
            "in-flight createOrder is orphaned at the venue"
        )
    finally:
        loop.add_signal_handler = original  # type: ignore[method-assign]
        _restore(saved)


async def test_shutdown_drains_before_closing_anything(app: Application) -> None:
    """Order matters more than speed.

    A critical section is held open while shutdown is asked for; ``shutdown``
    must wait for it rather than tearing the stack down underneath it.
    """
    released = asyncio.Event()
    entered = asyncio.Event()

    async def in_flight() -> None:
        async with app.lifecycle.critical("createOrder", symbol="BTC/USDT:USDT"):
            entered.set()
            await released.wait()

    order = asyncio.create_task(in_flight())
    await entered.wait()

    app.lifecycle.request_shutdown(reason="test")
    stopping = asyncio.create_task(app.shutdown())

    # Still draining: the order has not finished, so shutdown must not have.
    await asyncio.sleep(0.05)
    assert not stopping.done(), "shutdown outran the order it was supposed to wait for"

    released.set()
    await order
    await asyncio.wait_for(stopping, timeout=5)


class _Server:
    """A uvicorn server in the two ways that matter: asked to stop, or cancelled."""

    def __init__(self, *, stops_when_asked: bool = True) -> None:
        self._asked = asyncio.Event()
        self.stops_when_asked = stops_when_asked
        self.finished = False
        self.cancelled = False

    @property
    def should_exit(self) -> bool:
        return self._asked.is_set()

    @should_exit.setter
    def should_exit(self, value: bool) -> None:
        if value and self.stops_when_asked:
            self._asked.set()

    async def serve(self) -> None:
        try:
            await self._asked.wait()
            self.finished = True
        except asyncio.CancelledError:
            self.cancelled = True
            raise


async def test_a_cancelled_api_task_lets_the_server_finish_its_own_shutdown() -> None:
    """The supervisor cancels every task on SIGTERM, the server included.

    Cancelled mid-``receive()``, uvicorn's lifespan logged a ``CancelledError``
    traceback on every deploy of the client's VPS. The server must be told to
    stop and allowed to, and the task must still end as cancelled.
    """
    server = _Server()
    task = asyncio.create_task(serve_gracefully(server, grace_seconds=1.0))
    await asyncio.sleep(0.02)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert server.finished, "the server finished its own shutdown"
    assert not server.cancelled, "and was never cancelled underneath it"


async def test_a_server_that_will_not_stop_is_cancelled_after_the_grace() -> None:
    """The grace is a bound, not a promise: a wedged server cannot hold shutdown."""
    server = _Server(stops_when_asked=False)
    task = asyncio.create_task(serve_gracefully(server, grace_seconds=0.05))
    await asyncio.sleep(0.02)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=2)

    assert server.cancelled


async def test_a_drain_that_never_finishes_still_gives_up(app: Application) -> None:
    """The other half of the same decision.

    Waiting forever would make the service unstoppable, which is its own
    emergency -- and is why NSSM keeps TerminateProcess armed as a last resort
    behind the thirty-second console timeout.
    """
    stuck = asyncio.Event()

    async def never_finishes() -> None:
        async with app.lifecycle.critical("wedged"):
            await stuck.wait()

    task = asyncio.create_task(never_finishes())
    await asyncio.sleep(0.01)

    drained = await app.lifecycle.drain(deadline_seconds=0.05)
    assert drained is False, "a timed-out drain must report that it timed out"
    assert app.lifecycle.pending_critical, "and must still name what it was waiting for"

    stuck.set()
    await task
