"""Owner and system-state repositories."""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from src.db.base import utcnow
from src.db.models.owner import Owner, OwnerDefaults, SystemState
from src.db.repositories.base import Repository
from src.domain.enums import NotificationKind


class OwnerRepository(Repository):
    """Not owner-scoped, for the obvious reason: this is where an owner comes from."""

    async def get(self, owner_id: int) -> Owner | None:
        return await self.session.get(Owner, owner_id)

    async def list_all(self) -> Sequence[Owner]:
        """Every owner row.

        This system has one owner, so the only real use is checking that -- a
        second row means a misconfigured ``OWNER_TELEGRAM_ID``, not a feature.
        """
        return (await self.session.execute(select(Owner).order_by(Owner.id))).scalars().all()

    async def get_by_telegram_id(self, telegram_user_id: int) -> Owner | None:
        stmt = select(Owner).where(Owner.telegram_user_id == telegram_user_id)
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def ensure(self, telegram_user_id: int, **fields: object) -> Owner:
        """Get or create, without a read-then-write race.

        ``ON CONFLICT DO NOTHING`` then re-select: two concurrent first requests
        cannot create two owners.
        """
        stmt = (
            insert(Owner)
            .values(telegram_user_id=telegram_user_id, **fields)
            .on_conflict_do_nothing(index_elements=[Owner.telegram_user_id])
        )
        await self.session.execute(stmt)
        owner = await self.get_by_telegram_id(telegram_user_id)
        if owner is None:  # pragma: no cover - only reachable if the row vanished
            raise RuntimeError(f"owner {telegram_user_id} disappeared after upsert")
        return owner


class SystemStateRepository(Repository):
    """The singleton row holding the kill switch."""

    async def get(self) -> SystemState:
        """Read the row, creating it on first boot."""
        state = await self.session.get(SystemState, 1)
        if state is None:
            await self.session.execute(
                insert(SystemState).values(id=1).on_conflict_do_nothing(index_elements=["id"])
            )
            state = await self.session.get(SystemState, 1)
        if state is None:  # pragma: no cover
            raise RuntimeError("system_state row could not be created")
        return state

    async def engage_kill_switch(self, *, reason: str, by: str) -> None:
        """Stop all trading, and record who stopped it and why.

        Deliberately an UPDATE rather than a read-modify-write: engaging the kill
        switch must not be able to lose a race with anything.
        """
        await self.get()
        await self.session.execute(
            update(SystemState)
            .where(SystemState.id == 1)
            .values(
                kill_switch_engaged=True,
                kill_switch_reason=reason,
                engaged_by=by,
                engaged_at=utcnow(),
            )
        )

    async def release_kill_switch(self) -> None:
        await self.session.execute(
            update(SystemState)
            .where(SystemState.id == 1)
            .values(
                kill_switch_engaged=False,
                kill_switch_reason=None,
                engaged_by=None,
                engaged_at=None,
            )
        )

    async def pause_until(self, moment: dt.datetime) -> None:
        await self.get()
        await self.session.execute(
            update(SystemState).where(SystemState.id == 1).values(soft_pause_until=moment)
        )

    async def arm_live_trading(self, armed: bool) -> None:
        """Arm or disarm real money.

        The owner's half of the two gates on live trading; the other is
        deployment configuration, which this cannot reach and must not try to.
        Disarming takes effect on the next signal and touches nothing already
        open -- a position with a stop at the venue is safer left alone than
        closed at market by a settings change.
        """
        await self.get()
        await self.session.execute(
            update(SystemState).where(SystemState.id == 1).values(live_trading_armed=armed)
        )


class OwnerDefaultsRepository(Repository):
    """The tail of every resolution chain.

    Unscoped in the ``OwnerScopedRepository`` sense because the row *is* keyed
    by owner: ``owner_id`` is its primary key, so there is no way to write an
    unfiltered query here by accident.
    """

    async def get(self, owner_id: int) -> OwnerDefaults | None:
        return await self.session.get(OwnerDefaults, owner_id)

    async def muted_kinds(self, owner_id: int) -> frozenset[NotificationKind]:
        """Which notification kinds the owner has switched off in Telegram.

        Read by the dispatcher, not by ``enqueue``. Muting used to skip the
        insert altogether -- so a silenced kind produced no row, and since the
        dispatcher is also what tells the open Mini Apps that something changed,
        muting "position opened" silenced the positions screen too.
        """
        row = await self.get(owner_id)
        if row is None:
            return frozenset()
        kinds = set()
        for value in row.muted_notifications or ():
            try:
                kinds.add(NotificationKind(value))
            except ValueError:  # pragma: no cover - a kind removed in a release
                continue
        return frozenset(kinds)

    async def ensure(self, owner_id: int) -> OwnerDefaults:
        """Fetch the defaults row, creating it if this owner has none.

        Idempotent by ``ON CONFLICT DO NOTHING`` rather than by a read-then-write,
        which races with itself the first time two requests arrive together. The
        reference project created its defaults with a bare ``INSERT`` inside a
        chat handler and threw ``IntegrityError`` at the user on a second
        ``/start`` -- after the welcome message had already been sent.
        """
        stmt = (
            insert(OwnerDefaults)
            .values(owner_id=owner_id)
            .on_conflict_do_nothing(index_elements=["owner_id"])
        )
        await self.session.execute(stmt)
        row = await self.session.get(OwnerDefaults, owner_id)
        if row is None:  # pragma: no cover - the insert above guarantees it
            raise RuntimeError(f"owner_defaults row for owner {owner_id} could not be created")
        return row

    async def update(self, owner_id: int, **changes: object) -> OwnerDefaults:
        """Change one or more defaults.

        Takes effect immediately for every channel that has not overridden the
        field, because nothing was ever copied onto those channels. That is the
        behaviour the word "default" promises and the reference could not
        deliver.
        """
        row = await self.ensure(owner_id)
        for key, value in changes.items():
            if not hasattr(row, key):
                raise AttributeError(f"owner_defaults has no field {key!r}")
            setattr(row, key, value)
        return row
