"""Dialog state that survives a restart.

The point of putting this in PostgreSQL rather than a dictionary is that the
process can die between two turns of a conversation, so the tests exercise the
storage the way a restart does: write through one storage instance, read through
a fresh one.
"""

from __future__ import annotations

import pytest
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.base import StorageKey

from src.bot.storage import PostgresStorage, flatten

pytestmark = pytest.mark.integration


class Onboarding(StatesGroup):
    choosing_account = State()
    confirming = State()


@pytest.fixture
def storage(uow_factory) -> PostgresStorage:
    return PostgresStorage(uow_factory)


@pytest.fixture
def key() -> StorageKey:
    return StorageKey(bot_id=777, chat_id=424242, user_id=424242)


class TestState:
    async def test_nothing_is_remembered_about_a_conversation_that_never_started(
        self, storage: PostgresStorage, key: StorageKey
    ) -> None:
        assert await storage.get_state(key) is None
        assert await storage.get_data(key) == {}

    async def test_a_state_survives_a_restart(
        self, storage: PostgresStorage, uow_factory, key: StorageKey
    ) -> None:
        await storage.set_state(key, Onboarding.choosing_account)

        restarted = PostgresStorage(uow_factory)
        assert await restarted.get_state(key) == Onboarding.choosing_account.state

    async def test_a_state_can_be_cleared(self, storage: PostgresStorage, key: StorageKey) -> None:
        await storage.set_state(key, Onboarding.confirming)
        await storage.set_state(key, None)

        assert await storage.get_state(key) is None

    async def test_moving_state_does_not_lose_the_answers_collected_under_it(
        self, storage: PostgresStorage, key: StorageKey
    ) -> None:
        """The bug a single upsert of (state, data) has, and it reads as a
        dialog forgetting the question it just asked."""
        await storage.set_state(key, Onboarding.choosing_account)
        await storage.set_data(key, {"account": "bingx-demo"})
        await storage.set_state(key, Onboarding.confirming)

        assert await storage.get_data(key) == {"account": "bingx-demo"}
        assert await storage.get_state(key) == Onboarding.confirming.state


class TestData:
    async def test_data_survives_a_restart(
        self, storage: PostgresStorage, uow_factory, key: StorageKey
    ) -> None:
        await storage.set_data(key, {"percent": "50", "trade_id": 42})

        restarted = PostgresStorage(uow_factory)
        assert await restarted.get_data(key) == {"percent": "50", "trade_id": 42}

    async def test_update_merges_rather_than_replaces(
        self, storage: PostgresStorage, key: StorageKey
    ) -> None:
        await storage.set_data(key, {"trade_id": 42})
        merged = await storage.update_data(key, {"percent": "50"})

        assert merged == {"trade_id": 42, "percent": "50"}
        assert await storage.get_data(key) == merged

    async def test_storing_an_answer_does_not_disturb_the_state(
        self, storage: PostgresStorage, key: StorageKey
    ) -> None:
        await storage.set_state(key, Onboarding.confirming)
        await storage.update_data(key, {"percent": "50"})

        assert await storage.get_state(key) == Onboarding.confirming.state


class TestKeys:
    def test_every_part_of_the_key_is_in_it(self) -> None:
        """A forum topic and its parent chat must not share a row: the second
        conversation would resume in the middle of the first."""
        chat = StorageKey(bot_id=1, chat_id=2, user_id=3)
        topic = StorageKey(bot_id=1, chat_id=2, user_id=3, thread_id=9)

        assert flatten(chat) != flatten(topic)

    async def test_two_conversations_do_not_share_state(self, storage: PostgresStorage) -> None:
        one = StorageKey(bot_id=1, chat_id=2, user_id=3)
        two = StorageKey(bot_id=1, chat_id=2, user_id=4)

        await storage.set_data(one, {"who": "first"})
        await storage.set_data(two, {"who": "second"})

        assert await storage.get_data(one) == {"who": "first"}
        assert await storage.get_data(two) == {"who": "second"}
