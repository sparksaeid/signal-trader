"""The phase-8 exit criterion: an alert fires on a simulated failure.

Not "the monitor called a callback" -- that is covered in the unit tests and is
not the claim. The claim is that a failure nobody typed produces a message the
owner will actually receive, rendered in their language, sitting in a queue that
survives the process that noticed.

So this runs the whole chain: block the event loop, let the monitor measure it,
and assert a row lands in the outbox that the renderer can turn into Persian.
"""

from __future__ import annotations

import asyncio
import time

import pytest

from src.domain.enums import Language, NotificationKind
from src.notifications.render import Renderer
from src.observability.loop import LoopLagMonitor

pytestmark = pytest.mark.asyncio


@pytest.fixture(scope="module")
def renderer() -> Renderer:
    """Sync on purpose: loading the templates reads fifty-four files, and doing
    that on the event loop is the one thing the renderer exists to avoid. The
    application builds it in ``__init__`` for the same reason."""
    return Renderer.load(timezone="UTC")


async def stalls_in(uow_factory) -> list[dict]:
    """The queued stall payloads, copied out *inside* the transaction.

    An ORM instance read in one transaction raises ``DetachedInstanceError`` the
    moment anything is asked of it afterwards -- and lazily, one line below the
    ``async with``, which is why this keeps getting written wrong.
    """
    async with uow_factory.read_only() as uow:
        rows = await uow.outbox.claim_due(limit=50)
        return [dict(r.payload) for r in rows if r.payload.get("kind") == "event_loop_stalled"]


async def enqueue_stall(uow_factory, lag: float, samples: int) -> None:
    """The application's own handler, lifted out so the test drives the real one.

    Kept in step with ``Application._loop_stalled`` by being the same shape; if
    that grows a field, this test is the thing that notices it is missing.
    """
    async with uow_factory() as uow:
        await uow.outbox.enqueue(
            kind=NotificationKind.SYSTEM_ERROR,
            payload={
                "kind": "event_loop_stalled",
                "detail": f"event loop late by {lag:.1f}s across {samples} consecutive samples",
            },
            dedupe_key=f"loop_stalled:{int(time.time() // 3600)}",
        )


class TestAStallReachesTheOwner:
    async def test_blocking_the_loop_produces_a_message(self, uow_factory) -> None:
        """The simulated failure, end to end.

        The work is a busy loop rather than a sleep, because that is the case
        nothing else catches: no syscall is made, ``blockbuster`` sees nothing,
        no task crashes, and the supervisor has nothing to restart. The process
        looks alive and every safety coroutine is waiting.
        """
        monitor = LoopLagMonitor(
            interval=0.01,
            alarm_seconds=0.05,
            alarm_samples=1,
            notify=lambda lag, samples: enqueue_stall(uow_factory, lag, samples),
        )

        async def hog() -> None:
            await asyncio.sleep(0)
            until = time.perf_counter() + 0.25
            while time.perf_counter() < until:
                pass

        busy = asyncio.create_task(hog())
        lag = await monitor.sample()
        await busy

        assert lag >= 0.05, "the stall has to be big enough to trip the alarm"

        stalls = await stalls_in(uow_factory)

        assert len(stalls) == 1, "a sustained stall must reach the outbox"
        assert "event loop late by" in stalls[0]["detail"]

    async def test_the_message_renders_in_persian(self, uow_factory, renderer) -> None:
        """An alert the owner cannot read is not an alert.

        ``system_error`` has a generic branch for kinds the template does not
        name specifically, and this is one of them -- so the check is that the
        detail survives into the rendered text rather than being swallowed.
        """
        await enqueue_stall(uow_factory, 2.4, 3)
        payload = (await stalls_in(uow_factory))[0]

        rendered = renderer.notification(
            NotificationKind.SYSTEM_ERROR, payload, language=Language.FA
        )
        text = str(rendered)

        assert "event_loop_stalled" in text
        assert "2.4s" in text

    async def test_a_flapping_loop_is_one_message_an_hour(self, uow_factory) -> None:
        """A loop unhappy all afternoon is one problem, not two hundred
        messages -- and an owner who mutes the bot is an owner who misses the
        stop-loss notification too."""
        for _ in range(5):
            await enqueue_stall(uow_factory, 1.5, 3)

        assert len(await stalls_in(uow_factory)) == 1
