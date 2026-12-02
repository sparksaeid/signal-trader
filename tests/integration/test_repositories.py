"""Repository behaviour against a real database.

The constraint tests prove the schema rejects bad writes. These prove the code
above it behaves: owner isolation actually isolates, the idempotency primitives
actually deduplicate, and the gate lock actually serialises.
"""

from __future__ import annotations

import asyncio
import datetime as dt
from decimal import Decimal

import pytest

from src.db.models.account import ExchangeAccount
from src.db.models.channel import Channel, ChannelAccountRouting
from src.db.models.risk_profile import RiskProfile
from src.db.repositories.accounts import ExchangeAccountRepository, RiskProfileRepository
from src.db.repositories.identity import OwnerRepository, SystemStateRepository
from src.db.repositories.ingestion import ChannelRepository, RawMessageRepository
from src.db.repositories.ops import (
    AuditLogRepository,
    DailyStatRepository,
    IdempotencyRepository,
    NotificationOutboxRepository,
)
from src.db.uow import UnitOfWork
from src.domain.enums import (
    AuditActor,
    Environment,
    ExchangeCode,
    NotificationKind,
    OutboxStatus,
)
from src.security.crypto import DecryptionFailedError, SecretBox, generate_master_key

pytestmark = pytest.mark.integration


@pytest.fixture
def box() -> SecretBox:
    return SecretBox.from_settings_value(generate_master_key())


async def _account(session, owner, label="main") -> ExchangeAccount:
    account = ExchangeAccount(
        owner_id=owner.id,
        label=label,
        exchange_code=ExchangeCode.PAPER,
        environment=Environment.PAPER,
    )
    session.add(account)
    await session.flush()
    return account


async def _channel(session, owner, tg_chat_id=-1001) -> Channel:
    channel = Channel(owner_id=owner.id, tg_chat_id=tg_chat_id, title="Signals")
    session.add(channel)
    await session.flush()
    return channel


# --------------------------------------------------------------------------
# owner isolation -- the reference's cross-user P&L leak, made impossible
# --------------------------------------------------------------------------


async def test_a_repository_never_returns_another_owners_rows(session, owner, other_owner):
    await _account(session, owner, label="mine")
    await _account(session, other_owner, label="theirs")

    mine = ExchangeAccountRepository(session, owner.id)
    theirs = ExchangeAccountRepository(session, other_owner.id)

    assert [a.label for a in await mine.list_all()] == ["mine"]
    assert [a.label for a in await theirs.list_all()] == ["theirs"]


async def test_get_by_primary_key_is_still_owner_filtered(session, owner, other_owner):
    """`session.get()` would be one query shorter and would hand over another
    owner's row. This is why `get()` goes through `scoped()`."""
    foreign = await _account(session, other_owner, label="theirs")
    mine = ExchangeAccountRepository(session, owner.id)
    assert await mine.get(foreign.id) is None


async def test_count_is_owner_filtered(session, owner, other_owner):
    await _account(session, owner, label="a")
    await _account(session, other_owner, label="b")
    await _account(session, other_owner, label="c")
    assert await ExchangeAccountRepository(session, owner.id).count() == 1
    assert await ExchangeAccountRepository(session, other_owner.id).count() == 2


async def test_add_stamps_the_owner_so_a_caller_cannot_get_it_wrong(session, owner):
    repo = ChannelRepository(session, owner.id)
    channel = repo.add(Channel(tg_chat_id=-1234, title="X"))
    await session.flush()
    assert channel.owner_id == owner.id


# --------------------------------------------------------------------------
# idempotent ingestion
# --------------------------------------------------------------------------


async def test_recording_the_same_message_twice_returns_none_the_second_time(session, owner):
    """The caller can tell new work from already-seen without a second query."""
    channel = await _channel(session, owner)
    repo = RawMessageRepository(session, owner.id)

    args = {
        "channel_id": channel.id,
        "tg_chat_id": channel.tg_chat_id,
        "tg_message_id": 42,
        "text": "BTC long entry 50000 sl 49000",
        "posted_at": dt.datetime.now(dt.UTC),
    }
    first = await repo.record(**args)
    second = await repo.record(**args)

    assert first is not None
    assert second is None
    assert await repo.count() == 1


async def test_an_edit_is_recorded_as_a_new_revision(session, owner):
    channel = await _channel(session, owner)
    repo = RawMessageRepository(session, owner.id)
    base = {
        "channel_id": channel.id,
        "tg_chat_id": channel.tg_chat_id,
        "tg_message_id": 42,
        "posted_at": dt.datetime.now(dt.UTC),
    }
    assert await repo.record(**base, text="sl 49000") is not None
    assert await repo.record(**base, text="sl 49500", edit_revision=1) is not None
    assert await repo.count() == 2


async def test_a_repost_under_a_new_message_id_is_still_detectable(session, owner):
    """The unique constraint cannot catch this one -- a deleted-and-reposted
    signal arrives with a brand new message id -- so the text hash does."""
    channel = await _channel(session, owner)
    repo = RawMessageRepository(session, owner.id)
    text = "BTC long entry 50000 sl 49000"

    await repo.record(
        channel_id=channel.id,
        tg_chat_id=channel.tg_chat_id,
        tg_message_id=1,
        text=text,
        posted_at=dt.datetime.now(dt.UTC),
    )
    await session.flush()

    duplicate = await repo.recent_duplicate(
        channel_id=channel.id, text=text, within=dt.timedelta(hours=1)
    )
    assert duplicate is not None

    unseen = await repo.recent_duplicate(
        channel_id=channel.id, text="ETH short", within=dt.timedelta(hours=1)
    )
    assert unseen is None


async def test_watched_chat_ids_only_lists_enabled_channels(session, owner):
    """This set is the Telethon handler's whole filter; a disabled channel
    leaking into it means trading a channel the owner turned off."""
    await _channel(session, owner, tg_chat_id=-1001)
    off = await _channel(session, owner, tg_chat_id=-1002)
    off.is_enabled = False
    await session.flush()

    assert await ChannelRepository(session, owner.id).watched_chat_ids() == {-1001}


# --------------------------------------------------------------------------
# credentials
# --------------------------------------------------------------------------


async def test_credentials_round_trip_through_the_repository(session, owner, box):
    account = await _account(session, owner)
    repo = ExchangeAccountRepository(session, owner.id)

    await repo.set_credentials(account, box=box, api_key="key-abc", api_secret="secret-xyz")
    await session.flush()

    creds = repo.credentials(account, box=box)
    assert creds.api_key == "key-abc"
    assert creds.api_secret == "secret-xyz"


async def test_stored_credentials_are_not_the_plaintext(session, owner, box):
    account = await _account(session, owner)
    repo = ExchangeAccountRepository(session, owner.id)
    await repo.set_credentials(account, box=box, api_key="key-abc", api_secret="secret-xyz")
    await session.flush()

    assert b"key-abc" not in account.api_key_ct
    assert b"secret-xyz" not in account.api_secret_ct
    assert account.key_fingerprint and "key-abc" not in account.key_fingerprint


async def test_credentials_do_not_survive_being_moved_to_another_account(session, owner, box):
    """The AAD binds ciphertext to its row. Database write access is not enough
    to make the bot trade with someone else's key."""
    first = await _account(session, owner, label="a")
    second = await _account(session, owner, label="b")
    repo = ExchangeAccountRepository(session, owner.id)

    await repo.set_credentials(first, box=box, api_key="key-a", api_secret="secret-a")
    await session.flush()

    second.api_key_ct = first.api_key_ct
    second.api_secret_ct = first.api_secret_ct
    with pytest.raises(DecryptionFailedError):
        repo.credentials(second, box=box)


async def test_reading_credentials_that_were_never_set_is_an_error(session, owner, box):
    """Returning blanks would surface as a confusing auth failure at the venue."""
    account = await _account(session, owner)
    with pytest.raises(ValueError, match="no stored credentials"):
        ExchangeAccountRepository(session, owner.id).credentials(account, box=box)


async def test_credentials_cannot_be_encrypted_before_the_row_exists(session, owner, box):
    """The row id is part of the encryption context, so it has to exist first."""
    repo = ExchangeAccountRepository(session, owner.id)
    account = ExchangeAccount(
        owner_id=owner.id,
        label="unflushed",
        exchange_code=ExchangeCode.PAPER,
        environment=Environment.PAPER,
    )
    with pytest.raises(ValueError, match="flushed"):
        await repo.set_credentials(account, box=box, api_key="k", api_secret="s")


# --------------------------------------------------------------------------
# risk profile resolution
# --------------------------------------------------------------------------


def _profile(owner, name, **kw) -> RiskProfile:
    return RiskProfile(
        owner_id=owner.id,
        name=name,
        tp_count=1,
        tp_shares=[Decimal("100")],
        max_entries=1,
        entry_allocation=[Decimal("100")],
        **kw,
    )


async def test_resolution_prefers_the_route_then_the_account_then_the_default(session, owner):
    default = _profile(owner, "default", is_default=True)
    per_account = _profile(owner, "account")
    per_route = _profile(owner, "route")
    session.add_all([default, per_account, per_route])
    await session.flush()

    account = await _account(session, owner)
    channel = await _channel(session, owner)
    repo = RiskProfileRepository(session, owner.id)

    # Nothing set anywhere -> the owner default.
    resolved = await repo.resolve(channel_id=channel.id, exchange_account_id=account.id)
    assert resolved is not None and resolved.name == "default"

    # Account override beats the default.
    account.risk_profile_id = per_account.id
    await session.flush()
    resolved = await repo.resolve(channel_id=channel.id, exchange_account_id=account.id)
    assert resolved is not None and resolved.name == "account"

    # Route override beats the account.
    session.add(
        ChannelAccountRouting(
            owner_id=owner.id,
            channel_id=channel.id,
            exchange_account_id=account.id,
            risk_profile_id=per_route.id,
        )
    )
    await session.flush()
    resolved = await repo.resolve(channel_id=channel.id, exchange_account_id=account.id)
    assert resolved is not None and resolved.name == "route"


async def test_resolution_never_crosses_owners(session, owner, other_owner):
    session.add(_profile(other_owner, "theirs", is_default=True))
    await session.flush()
    account = await _account(session, owner)

    resolved = await RiskProfileRepository(session, owner.id).resolve(
        channel_id=None, exchange_account_id=account.id
    )
    assert resolved is None


# --------------------------------------------------------------------------
# daily stats -- the gate serialization point
# --------------------------------------------------------------------------


async def test_the_daily_stat_row_is_created_on_first_use(session, owner):
    account = await _account(session, owner)
    repo = DailyStatRepository(session, owner.id)
    stat = await repo.get_for_update(exchange_account_id=account.id, stat_date=dt.date(2026, 8, 20))
    assert stat.sl_count == 0
    assert stat.realized_pnl_usd == Decimal("0")


async def test_the_daily_stat_row_is_reused_not_duplicated(session, owner):
    account = await _account(session, owner)
    repo = DailyStatRepository(session, owner.id)
    day = dt.date(2026, 8, 20)

    first = await repo.get_for_update(exchange_account_id=account.id, stat_date=day)
    first.sl_count = 2
    await session.flush()

    second = await repo.get_for_update(exchange_account_id=account.id, stat_date=day)
    assert second.id == first.id
    assert second.sl_count == 2


async def test_recording_a_close_updates_the_right_counter(session, owner):
    account = await _account(session, owner)
    repo = DailyStatRepository(session, owner.id)
    stat = await repo.get_for_update(exchange_account_id=account.id, stat_date=dt.date(2026, 8, 20))

    await repo.record_close(stat, pnl=Decimal("-25"), fees=Decimal("1"), was_stop=True)
    await repo.record_close(stat, pnl=Decimal("60"), fees=Decimal("1"), was_stop=False)

    assert stat.sl_count == 1
    assert stat.tp_count == 1
    assert stat.realized_pnl_usd == Decimal("35")
    assert stat.fees_usd == Decimal("2")


async def test_the_gate_lock_actually_blocks_a_second_transaction(db_engine):
    """Two signals arriving at once must queue, not race.

    Proven the only way that means anything: two real connections, the second
    genuinely waiting on the first's row lock. That needs *committed* rows, so
    this test builds and tears down its own owner rather than using the shared
    fixture, whose transaction is rolled back and invisible to other connections.
    """
    from sqlalchemy import delete
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.db.models.ops import DailyStat
    from src.db.models.owner import Owner

    day = dt.date(2026, 8, 21)

    async with AsyncSession(db_engine) as setup, setup.begin():
        lock_owner = Owner(telegram_user_id=777001, username="lock-test")
        setup.add(lock_owner)
        await setup.flush()
        account = ExchangeAccount(
            owner_id=lock_owner.id,
            label="lock-test",
            exchange_code=ExchangeCode.PAPER,
            environment=Environment.PAPER,
        )
        setup.add(account)
        await setup.flush()
        owner_id, account_id = lock_owner.id, account.id

    holder_has_lock = asyncio.Event()
    release_holder = asyncio.Event()
    second_acquired = asyncio.Event()

    async def holder() -> None:
        async with AsyncSession(db_engine) as s, s.begin():
            await DailyStatRepository(s, owner_id).get_for_update(
                exchange_account_id=account_id, stat_date=day
            )
            holder_has_lock.set()
            await release_holder.wait()

    async def contender() -> None:
        await holder_has_lock.wait()
        async with AsyncSession(db_engine) as s, s.begin():
            await DailyStatRepository(s, owner_id).get_for_update(
                exchange_account_id=account_id, stat_date=day
            )
            second_acquired.set()

    holder_task = asyncio.create_task(holder())
    contender_task = asyncio.create_task(contender())
    try:
        await asyncio.wait_for(holder_has_lock.wait(), timeout=10)
        # The contender must NOT get through while the holder has the row.
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(second_acquired.wait(), timeout=1.0)

        release_holder.set()
        # ...and must get through promptly once the holder commits.
        await asyncio.wait_for(second_acquired.wait(), timeout=10)
    finally:
        release_holder.set()
        await asyncio.gather(holder_task, contender_task, return_exceptions=True)
        async with AsyncSession(db_engine) as cleanup, cleanup.begin():
            await cleanup.execute(delete(DailyStat).where(DailyStat.owner_id == owner_id))
            await cleanup.execute(
                delete(ExchangeAccount).where(ExchangeAccount.owner_id == owner_id)
            )
            await cleanup.execute(delete(Owner).where(Owner.id == owner_id))


# --------------------------------------------------------------------------
# outbox
# --------------------------------------------------------------------------


async def test_an_outbox_entry_is_queued_pending(session, owner):
    repo = NotificationOutboxRepository(session, owner.id)
    item = await repo.enqueue(kind=NotificationKind.POSITION_OPENED, payload={"trade_id": 1})
    assert item is not None
    assert item.status is OutboxStatus.PENDING
    assert item.attempts == 0


async def test_a_deduped_notification_is_only_queued_once(session, owner):
    """ "TP1 hit on trade 42" must not arrive three times because three code
    paths noticed it."""
    repo = NotificationOutboxRepository(session, owner.id)
    first = await repo.enqueue(
        kind=NotificationKind.TP_HIT, payload={"n": 1}, dedupe_key="trade:42:tp:1"
    )
    second = await repo.enqueue(
        kind=NotificationKind.TP_HIT, payload={"n": 1}, dedupe_key="trade:42:tp:1"
    )
    assert first is not None
    assert second is None


async def test_claim_due_returns_pending_work(session, owner):
    repo = NotificationOutboxRepository(session, owner.id)
    await repo.enqueue(kind=NotificationKind.SIGNAL_RECEIVED, payload={})
    await session.flush()
    assert len(await repo.claim_due()) == 1


async def test_a_failure_backs_off_and_eventually_gives_up(session, owner):
    """Retrying forever is how a broken template turns into an infinite loop."""
    repo = NotificationOutboxRepository(session, owner.id)
    item = await repo.enqueue(kind=NotificationKind.SYSTEM_ERROR, payload={})
    assert item is not None

    await repo.mark_failed(item, error="telegram 429", max_attempts=3)
    assert item.status is OutboxStatus.FAILED
    assert item.attempts == 1
    assert item.next_attempt_at > dt.datetime.now(dt.UTC)

    await repo.mark_failed(item, error="telegram 429", max_attempts=3)
    await repo.mark_failed(item, error="telegram 429", max_attempts=3)
    assert item.status is OutboxStatus.DEAD


async def test_marking_sent_clears_the_error(session, owner):
    repo = NotificationOutboxRepository(session, owner.id)
    item = await repo.enqueue(kind=NotificationKind.DAILY_SUMMARY, payload={})
    assert item is not None
    await repo.mark_failed(item, error="boom")
    await repo.mark_sent(item)
    assert item.status is OutboxStatus.SENT
    assert item.last_error is None
    assert item.sent_at is not None


# --------------------------------------------------------------------------
# idempotency keys
# --------------------------------------------------------------------------


async def test_replaying_a_key_returns_the_cached_response(session):
    repo = IdempotencyRepository(session)
    await repo.remember(
        key="k1", endpoint="/trades/1/close", request_hash="h1", response={"ok": True}
    )
    await session.flush()
    assert await repo.replay(key="k1", request_hash="h1") == {"ok": True}


async def test_an_unknown_key_is_not_a_replay(session):
    assert await IdempotencyRepository(session).replay(key="nope", request_hash="h") is None


async def test_reusing_a_key_with_a_different_body_is_rejected(session):
    """That is a caller bug, not a retry -- serving the cached answer would hide it."""
    repo = IdempotencyRepository(session)
    await repo.remember(key="k2", endpoint="/e", request_hash="h1", response={"ok": True})
    await session.flush()
    with pytest.raises(ValueError, match="different request body"):
        await repo.replay(key="k2", request_hash="h2")


# --------------------------------------------------------------------------
# identity, system state, audit
# --------------------------------------------------------------------------


async def test_ensuring_an_owner_twice_creates_one_row(session):
    repo = OwnerRepository(session)
    first = await repo.ensure(555001, username="a")
    second = await repo.ensure(555001, username="a")
    assert first.id == second.id


async def test_the_system_state_row_is_created_on_first_read(session):
    state = await SystemStateRepository(session).get()
    assert state.id == 1
    assert state.kill_switch_engaged is False
    assert state.is_trading_allowed is True


async def test_the_kill_switch_persists_and_records_who_engaged_it(session):
    repo = SystemStateRepository(session)
    await repo.engage_kill_switch(reason="executor crashed 5x", by="supervisor")
    await session.flush()
    await session.refresh(await repo.get())

    state = await repo.get()
    assert state.kill_switch_engaged is True
    assert state.kill_switch_reason == "executor crashed 5x"
    assert state.engaged_by == "supervisor"
    assert state.engaged_at is not None
    assert state.is_trading_allowed is False


async def test_the_kill_switch_can_be_released(session):
    repo = SystemStateRepository(session)
    await repo.engage_kill_switch(reason="x", by="owner")
    await session.flush()
    await repo.release_kill_switch()
    await session.flush()
    state = await repo.get()
    await session.refresh(state)
    assert state.kill_switch_engaged is False
    assert state.is_trading_allowed is True


async def test_a_soft_pause_blocks_trading_until_it_expires(session):
    repo = SystemStateRepository(session)
    await repo.pause_until(dt.datetime.now(dt.UTC) + dt.timedelta(hours=1))
    await session.flush()
    state = await repo.get()
    await session.refresh(state)
    assert state.is_trading_allowed is False


async def test_audit_entries_are_retrievable_per_entity(session, owner):
    repo = AuditLogRepository(session, owner.id)
    await repo.record(
        actor=AuditActor.OWNER,
        action="risk_profile.update",
        entity_type="risk_profile",
        entity_id=7,
        before={"leverage": 5},
        after={"leverage": 10},
    )
    await session.flush()

    entries = await repo.for_entity(entity_type="risk_profile", entity_id=7)
    assert len(entries) == 1
    assert entries[0].before == {"leverage": 5}
    assert entries[0].after == {"leverage": 10}


# --------------------------------------------------------------------------
# unit of work
# --------------------------------------------------------------------------


async def test_the_unit_of_work_exposes_every_repository_on_one_session(session, owner):
    uow = UnitOfWork(session, owner_id=owner.id)
    assert uow.accounts.session is session
    assert uow.trades.owner_id == owner.id
    # cached_property: the same object each time, so a caller cannot accidentally
    # end up with two repositories holding divergent state.
    assert uow.accounts is uow.accounts
