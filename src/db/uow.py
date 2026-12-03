"""Unit of work.

One session, one transaction, one owner, all the repositories. A caller writes::

    async with uow_factory() as uow:
        trade = uow.trades.add(Trade(...))
        await uow.audit.record(action="open", entity_type="trade")
        await uow.outbox.enqueue(kind=NotificationKind.POSITION_OPENED, payload={...})
    # one commit, or none at all

The point is the last line. The reference opened a fresh session per CRUD
function, so a single logical operation spanned several independent
transactions: a trade could be written while its notification was lost, or an
order could reach the exchange while the row describing it rolled back.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from functools import cached_property

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.db.repositories.accounts import ExchangeAccountRepository, RiskProfileRepository
from src.db.repositories.billing import (
    BillingAdminRepository,
    PaymentRepository,
    SubscriptionPlanRepository,
    SubscriptionRepository,
)
from src.db.repositories.bot import BotDialogStateRepository
from src.db.repositories.identity import (
    OwnerDefaultsRepository,
    OwnerRepository,
    SystemStateRepository,
)
from src.db.repositories.ingestion import (
    ChannelRepository,
    RawMessageRepository,
    RouteResolver,
    RoutingRepository,
)
from src.db.repositories.mt5 import (
    Mt5CommandRepository,
    Mt5EventRepository,
    Mt5LinkLookup,
    Mt5LinkRepository,
)
from src.db.repositories.ops import (
    AuditLogRepository,
    DailyCounterRepository,
    DailyStatRepository,
    IdempotencyRepository,
    NotificationOutboxRepository,
)
from src.db.repositories.telegram import TelegramSessionLookup, TelegramSessionRepository
from src.db.repositories.trading import (
    ExchangeOrderRepository,
    FillRepository,
    ParsedSignalRepository,
    SignalTargetRepository,
    TradeRepository,
)


class UnitOfWork:
    """Repositories bound to one session and one owner.

    Repositories are built lazily, so a transaction that touches two tables does
    not construct eleven objects.
    """

    def __init__(self, session: AsyncSession, owner_id: int) -> None:
        self.session = session
        self.owner_id = owner_id

    # -- owner-scoped ------------------------------------------------------

    @cached_property
    def accounts(self) -> ExchangeAccountRepository:
        return ExchangeAccountRepository(self.session, self.owner_id)

    @cached_property
    def risk_profiles(self) -> RiskProfileRepository:
        return RiskProfileRepository(self.session, self.owner_id)

    @cached_property
    def channels(self) -> ChannelRepository:
        return ChannelRepository(self.session, self.owner_id)

    @cached_property
    def routes(self) -> RoutingRepository:
        return RoutingRepository(self.session, self.owner_id)

    @cached_property
    def routing(self) -> RouteResolver:
        """Where a channel's signals go, with the whole chain already applied."""
        return RouteResolver(self.session, self.owner_id)

    @cached_property
    def messages(self) -> RawMessageRepository:
        return RawMessageRepository(self.session, self.owner_id)

    @cached_property
    def signals(self) -> ParsedSignalRepository:
        return ParsedSignalRepository(self.session, self.owner_id)

    @cached_property
    def trades(self) -> TradeRepository:
        return TradeRepository(self.session, self.owner_id)

    @cached_property
    def orders(self) -> ExchangeOrderRepository:
        return ExchangeOrderRepository(self.session, self.owner_id)

    @cached_property
    def fills(self) -> FillRepository:
        return FillRepository(self.session, self.owner_id)

    @cached_property
    def daily_stats(self) -> DailyStatRepository:
        return DailyStatRepository(self.session, self.owner_id)

    @cached_property
    def counters(self) -> DailyCounterRepository:
        """Named per-day counters that must survive a restart -- the LLM ceiling."""
        return DailyCounterRepository(self.session, self.owner_id)

    @cached_property
    def outbox(self) -> NotificationOutboxRepository:
        return NotificationOutboxRepository(self.session, self.owner_id)

    @cached_property
    def audit(self) -> AuditLogRepository:
        return AuditLogRepository(self.session, self.owner_id)

    # -- unscoped ----------------------------------------------------------

    @cached_property
    def owners(self) -> OwnerRepository:
        return OwnerRepository(self.session)

    @cached_property
    def defaults(self) -> OwnerDefaultsRepository:
        return OwnerDefaultsRepository(self.session)

    @cached_property
    def system(self) -> SystemStateRepository:
        return SystemStateRepository(self.session)

    @cached_property
    def bot_state(self) -> BotDialogStateRepository:
        """Where a Telegram conversation is, mid-dialog. Not owner-scoped: the
        key arrives from Telegram before anything knows who is speaking."""
        return BotDialogStateRepository(self.session)

    @cached_property
    def idempotency(self) -> IdempotencyRepository:
        return IdempotencyRepository(self.session)

    @cached_property
    def targets(self) -> SignalTargetRepository:
        return SignalTargetRepository(self.session)

    # -- billing and access ------------------------------------------------

    @cached_property
    def plans(self) -> SubscriptionPlanRepository:
        return SubscriptionPlanRepository(self.session)

    @cached_property
    def subscriptions(self) -> SubscriptionRepository:
        return SubscriptionRepository(self.session, self.owner_id)

    @cached_property
    def payments(self) -> PaymentRepository:
        return PaymentRepository(self.session, self.owner_id)

    @cached_property
    def billing_admin(self) -> BillingAdminRepository:
        """Cross-tenant billing. Callers must have checked the admin role."""
        return BillingAdminRepository(self.session)

    # -- Telegram and MT5 --------------------------------------------------

    @cached_property
    def telegram(self) -> TelegramSessionRepository:
        return TelegramSessionRepository(self.session, self.owner_id)

    @cached_property
    def telegram_lookup(self) -> TelegramSessionLookup:
        """Cross-tenant session listing, for the supervisor only."""
        return TelegramSessionLookup(self.session)

    @cached_property
    def mt5_links(self) -> Mt5LinkRepository:
        return Mt5LinkRepository(self.session, self.owner_id)

    @cached_property
    def mt5_commands(self) -> Mt5CommandRepository:
        return Mt5CommandRepository(self.session, self.owner_id)

    @cached_property
    def mt5_events(self) -> Mt5EventRepository:
        return Mt5EventRepository(self.session, self.owner_id)

    @cached_property
    def mt5_lookup(self) -> Mt5LinkLookup:
        return Mt5LinkLookup(self.session)

    # -- transaction control ------------------------------------------------

    async def flush(self) -> None:
        """Assign primary keys without ending the transaction.

        Needed before encrypting credentials, whose AAD includes the row id.
        """
        await self.session.flush()

    async def commit(self) -> None:
        await self.session.commit()

    async def rollback(self) -> None:
        await self.session.rollback()


class UnitOfWorkFactory:
    """Builds units of work for one owner.

    The root factory is constructed without an owner. API dependencies call
    :meth:`for_owner` with the verified JWT subject, and background components
    are given a bound factory when their tenant runtime is built. Calling the
    root factory directly is a programming error, not a default tenant.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        owner_id: int | None = None,
    ) -> None:
        self._session_factory = session_factory
        self.owner_id = owner_id

    def for_owner(self, owner_id: int) -> UnitOfWorkFactory:
        """A factory bound to one tenant. Cheap; no I/O."""
        if owner_id <= 0:
            raise ValueError(f"owner id must be positive, got {owner_id}")
        return UnitOfWorkFactory(self._session_factory, owner_id)

    def _require_owner(self) -> int:
        if self.owner_id is None:
            raise RuntimeError(
                "this unit-of-work factory is not bound to an owner; call for_owner(owner_id) first"
            )
        return self.owner_id

    @asynccontextmanager
    async def unscoped(self) -> AsyncIterator[UnitOfWork]:
        """A transaction for identity work before an owner id is known.

        Only the unscoped repositories (`owners`, `plans`, `billing_admin`) may
        be used here. A scoped repository would see ``owner_id = 0`` and return
        nothing, which is obvious in tests and impossible to reach by accident
        from a request that already has a claim.
        """
        async with self._session_factory() as session:
            uow = UnitOfWork(session, 0)
            try:
                yield uow
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    @asynccontextmanager
    async def read_unscoped(self) -> AsyncIterator[UnitOfWork]:
        """A read-only transaction with no tenant.

        For health checks and operator screens that ask about the deployment
        rather than one owner. It cannot use a scoped repository, by
        construction: ``owner_id`` is 0 and every scoped query returns nothing.
        """
        async with self._session_factory() as session:
            try:
                yield UnitOfWork(session, 0)
            finally:
                await session.rollback()

    @asynccontextmanager
    async def __call__(self) -> AsyncIterator[UnitOfWork]:
        """Open a transaction that commits on success and rolls back on anything else."""
        owner_id = self._require_owner()
        async with self._session_factory() as session:
            uow = UnitOfWork(session, owner_id)
            try:
                yield uow
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    @asynccontextmanager
    async def read_only(self) -> AsyncIterator[UnitOfWork]:
        """A transaction that always rolls back.

        For queries, and for anything that must be *incapable* of writing --
        a report should not be able to change the data it is reporting on.
        """
        owner_id = self._require_owner()
        async with self._session_factory() as session:
            try:
                yield UnitOfWork(session, owner_id)
            finally:
                await session.rollback()


UnitOfWorkContext = Callable[[], AsyncIterator[UnitOfWork]]

__all__ = ["UnitOfWork", "UnitOfWorkContext", "UnitOfWorkFactory"]
