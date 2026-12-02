"""aiogram's dialog state, kept in PostgreSQL.

The plan ruled out ``MemoryStorage`` before the bot existed, and the reason is
one sentence: a dialog that lives in a dictionary forgets where it was every
time the process restarts, and a dialog that has forgotten where it was answers
the next message as though it were the answer to the previous question.

Today's four commands are stateless -- a confirmation travels in the callback
data, which is better than a state machine for something one tap wide. This
exists so that the first flow that genuinely needs several turns does not have
to decide where state lives while also deciding what the flow is.

Every method is one short transaction. That is affordable because there is one
owner and one conversation: this table sees a handful of writes a day, not a
handful a second.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from aiogram.fsm.state import State
from aiogram.fsm.storage.base import BaseStorage, StorageKey

from src.config.logging import get_logger
from src.db.uow import UnitOfWorkFactory

log = get_logger(__name__)

#: Separator for the flattened key. A colon cannot appear in any of the parts:
#: four are integers and the fifth is aiogram's own ``destiny`` string, which is
#: a literal in the library.
SEPARATOR = ":"


def flatten(key: StorageKey) -> str:
    """aiogram's key as one string.

    Every field is included, including the two that are usually ``None``. Left
    out, a forum topic and its parent chat would share a row -- and the second
    conversation would resume in the middle of the first.
    """
    return SEPARATOR.join(
        str(part)
        for part in (
            key.bot_id,
            key.chat_id,
            key.user_id,
            key.thread_id or 0,
            key.business_connection_id or "-",
            key.destiny,
        )
    )


class PostgresStorage(BaseStorage):
    """Dialog state that survives a restart."""

    def __init__(self, uow_factory: UnitOfWorkFactory) -> None:
        self._uow = uow_factory

    async def set_state(self, key: StorageKey, state: State | str | None = None) -> None:
        name = state.state if isinstance(state, State) else state
        async with self._uow() as uow:
            await uow.bot_state.set_state(
                key=flatten(key),
                bot_id=key.bot_id,
                chat_id=key.chat_id,
                user_id=key.user_id,
                state=name,
            )

    async def get_state(self, key: StorageKey) -> str | None:
        async with self._uow.read_only() as uow:
            row = await uow.bot_state.get(flatten(key))
            return row.state if row is not None else None

    async def set_data(self, key: StorageKey, data: Mapping[str, Any]) -> None:
        async with self._uow() as uow:
            await uow.bot_state.set_data(
                key=flatten(key),
                bot_id=key.bot_id,
                chat_id=key.chat_id,
                user_id=key.user_id,
                data=dict(data),
            )

    async def get_data(self, key: StorageKey) -> dict[str, Any]:
        async with self._uow.read_only() as uow:
            row = await uow.bot_state.get(flatten(key))
            return dict(row.data or {}) if row is not None else {}

    async def update_data(self, key: StorageKey, data: Mapping[str, Any]) -> dict[str, Any]:
        """Merge, in one transaction, over a locked row.

        The inherited implementation reads and then writes in two separate
        transactions, which loses one of two answers that arrive together. There
        is one owner here so that is unlikely rather than impossible -- and the
        fix is a keyword argument, which is cheaper than reasoning about when it
        would matter.
        """
        flat = flatten(key)
        async with self._uow() as uow:
            row = await uow.bot_state.get(flat, for_update=True)
            merged = {**(dict(row.data or {}) if row is not None else {}), **dict(data)}
            await uow.bot_state.set_data(
                key=flat,
                bot_id=key.bot_id,
                chat_id=key.chat_id,
                user_id=key.user_id,
                data=merged,
            )
        return dict(merged)

    async def close(self) -> None:
        """Nothing to close: the connection pool belongs to the application."""


__all__ = ["SEPARATOR", "PostgresStorage", "flatten"]
