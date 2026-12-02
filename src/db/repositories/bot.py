"""The bot's dialog state, read and written the way everything else is.

Small, and still a repository rather than raw SQL inside the storage class: the
rule here is that statements live in ``db/repositories`` and are tested against a
real database, and one exception is how a codebase stops having that rule.

Two writers rather than one with optional arguments, because the two are
genuinely different operations. Setting a state must not clear the answers
collected under it, and storing an answer must not disturb the state -- which is
exactly the bug a single ``upsert(state, data)`` has, and it surfaces as a dialog
that forgets the question it just asked.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.dialects.postgresql import insert

from src.db.models.bot import BotDialogState
from src.db.repositories.base import Repository


class BotDialogStateRepository(Repository):
    """One row per conversation, upserted.

    Upserted rather than read-then-written because ``/start`` twice in one
    second is something a person on a slow connection really does, and the
    reference project answered the second one with an integrity error -- after
    it had already sent the welcome message.
    """

    async def get(self, key: str, *, for_update: bool = False) -> BotDialogState | None:
        """The row, optionally locked for the rest of the transaction.

        The lock is for ``update_data``, which is a read-modify-write and would
        otherwise lose one of two answers arriving together. One owner makes
        that unlikely rather than impossible, and the fix costs a keyword.
        """
        return await self.session.get(BotDialogState, key, with_for_update=for_update)

    async def set_state(
        self, *, key: str, bot_id: int, chat_id: int, user_id: int, state: str | None
    ) -> None:
        await self._upsert(
            key=key,
            bot_id=bot_id,
            chat_id=chat_id,
            user_id=user_id,
            state=state,
            data={},
            update={"state": state},
        )

    async def set_data(
        self, *, key: str, bot_id: int, chat_id: int, user_id: int, data: dict[str, Any]
    ) -> None:
        await self._upsert(
            key=key,
            bot_id=bot_id,
            chat_id=chat_id,
            user_id=user_id,
            state=None,
            data=data,
            update={"data": data},
        )

    async def _upsert(self, *, update: dict[str, Any], **values: Any) -> None:
        await self.session.execute(
            insert(BotDialogState)
            .values(**values)
            .on_conflict_do_update(index_elements=["key"], set_=update)
        )


__all__ = ["BotDialogStateRepository"]
