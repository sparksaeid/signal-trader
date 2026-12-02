"""One owner's events never reach another owner's socket."""

from __future__ import annotations

import asyncio

import pytest

from src.api.hub import Hub

pytestmark = pytest.mark.asyncio


async def test_two_tenants_have_two_streams() -> None:
    hub = Hub()
    with hub.subscribe(owner_id=1) as one, hub.subscribe(owner_id=2) as two:
        hub.publish("position.opened", {"trade_id": 7}, owner_id=1)
        hub.publish("position.opened", {"trade_id": 8}, owner_id=2)

        assert (await asyncio.wait_for(one.next(), 1)).data["trade_id"] == 7
        assert (await asyncio.wait_for(two.next(), 1)).data["trade_id"] == 8

        with pytest.raises(TimeoutError):
            await asyncio.wait_for(one.next(), 0.05)


async def test_replay_is_per_tenant() -> None:
    hub = Hub()
    hub.publish("a", {"owner": 1}, owner_id=1)
    hub.publish("b", {"owner": 2}, owner_id=2)
    hub.publish("c", {"owner": 1}, owner_id=1)

    one, gapped = hub.replay(0, owner_id=1)
    assert [event.type for event in one] == ["a", "c"]
    assert gapped is False

    two, _ = hub.replay(0, owner_id=2)
    assert [event.type for event in two] == ["b"]


async def test_a_new_sequence_does_not_leak_another_tenants_count() -> None:
    hub = Hub()
    for _ in range(3):
        hub.publish("a", owner_id=1)
    assert hub.seq_for(1) == 3
    assert hub.seq_for(2) == 0
    hub.publish("b", owner_id=2)
    assert hub.seq_for(1) == 3
    assert hub.seq_for(2) == 1
