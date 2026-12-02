"""The live event hub: sequence numbers, replay, and what happens when a phone
cannot keep up.

The hub exists to make one thing possible -- telling a reconnecting client
exactly what it missed. A stale screen and a full refetch are both wrong
answers, and the sequence number is what buys the third option. So most of what
is asserted here is about the *edges* of that: a gap longer than the buffer, a
subscriber that stopped reading, a client that was never connected at all.
"""

from __future__ import annotations

import pytest

from src.api.hub import Hub, Subscription

pytestmark = pytest.mark.unit


class TestSequencing:
    def test_it_starts_at_zero_and_counts_up(self) -> None:
        """Zero means "nothing has happened", which a client needs to be able
        to say when it connects for the first time."""
        hub = Hub()
        assert hub.seq == 0
        assert hub.publish("a").seq == 1
        assert hub.publish("b").seq == 2

    def test_every_event_carries_its_own_number(self) -> None:
        hub = Hub()
        first = hub.publish("position.opened", {"trade_id": 1})
        second = hub.publish("position.closed", {"trade_id": 1})
        assert (first.seq, second.seq) == (1, 2)
        assert first.as_frame()["data"]["trade_id"] == 1


class TestReplay:
    def test_a_reconnecting_client_gets_exactly_what_it_missed(self) -> None:
        hub = Hub()
        for i in range(5):
            hub.publish(f"e{i}")

        missed, gapped = hub.replay(since_seq=2)

        assert [e.seq for e in missed] == [3, 4, 5]
        assert gapped is False

    def test_a_first_connection_gets_nothing_and_no_gap(self) -> None:
        """Nothing has happened, so there is nothing to have missed."""
        hub = Hub()
        missed, gapped = hub.replay(since_seq=0)
        assert missed == []
        assert gapped is False

    def test_a_gap_older_than_the_buffer_is_reported(self) -> None:
        """The load-bearing case.

        A client handed a partial stream with no warning renders it as
        complete, which is how a filled take-profit goes unnoticed. It has to
        be *told* to refetch.
        """
        hub = Hub(buffer=3)
        for i in range(10):
            hub.publish(f"e{i}")

        missed, gapped = hub.replay(since_seq=2)

        assert gapped is True, "events 3..7 are gone; the client must refetch"
        assert [e.seq for e in missed] == [8, 9, 10]

    def test_the_boundary_is_not_a_gap(self) -> None:
        """Asking from exactly the oldest retained event is complete coverage,
        and an off-by-one here would send clients to REST for nothing."""
        hub = Hub(buffer=3)
        for i in range(5):
            hub.publish(f"e{i}")
        # Buffer holds 3, 4, 5. A client that last saw 2 is served exactly.
        _missed, gapped = hub.replay(since_seq=2)
        assert gapped is False

    def test_a_client_ahead_of_the_hub_is_not_served_backwards(self) -> None:
        """After a restart the hub's counter begins again at zero while a
        client still holds a larger number. It must not be handed old events as
        if they were new."""
        hub = Hub()
        hub.publish("a")
        missed, gapped = hub.replay(since_seq=99)
        assert missed == []
        # And it must be told to refetch. Whatever moved while the server was
        # down is in no history at all, and "no gap" left the positions screen
        # showing the world from before the restart.
        assert gapped is True

    def test_a_client_ahead_of_an_empty_hub_refetches(self) -> None:
        """The restart as it really happens: nothing published yet since boot."""
        _missed, gapped = Hub().replay(since_seq=57)
        assert gapped is True

    def test_the_buffer_is_bounded(self) -> None:
        hub = Hub(buffer=5)
        for i in range(50):
            hub.publish(f"e{i}")
        missed, _ = hub.replay(since_seq=0)
        assert len(missed) == 5


class TestFanOut:
    @pytest.mark.asyncio
    async def test_publishing_reaches_every_subscriber(self) -> None:
        """Two phones, one event, both told."""
        hub = Hub()
        with hub.subscribe() as one, hub.subscribe() as two:
            hub.publish("position.opened", {"trade_id": 7})
            assert hub.subscribers == 2

            first = await one.next()
            second = await two.next()

        assert first.seq == second.seq == 1
        assert first.data["trade_id"] == 7
        assert second.data["trade_id"] == 7

    def test_leaving_the_context_detaches(self) -> None:
        """A closed socket must stop costing anything."""
        hub = Hub()
        with hub.subscribe():
            assert hub.subscribers == 1
        assert hub.subscribers == 0

    def test_publishing_with_nobody_listening_is_fine(self) -> None:
        """The common case at 4am: the event is still recorded for replay."""
        hub = Hub()
        hub.publish("position.opened")
        assert hub.seq == 1
        assert hub.replay(0)[0][0].type == "position.opened"

    def test_a_subscriber_that_stopped_reading_is_dropped_from_not_waited_on(
        self,
    ) -> None:
        """Publishing is called from inside the outbox dispatcher, which has a
        stop-loss notification to finish delivering. One slow phone must cost
        that phone its place, never stall the producer.
        """
        hub = Hub()
        subscription = Subscription(hub)
        hub.attach(subscription)

        for i in range(500):
            hub.publish(f"e{i}")

        assert subscription.dropped > 0, "the queue is bounded, so some were dropped"
        # And the hub itself is unharmed: it kept counting.
        assert hub.seq == 500
