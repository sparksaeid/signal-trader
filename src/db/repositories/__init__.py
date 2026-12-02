"""Repositories.

Every owner-scoped repository builds its queries from
``OwnerScopedRepository.scoped()``, which applies the owner filter in one place.
``tests/unit/test_repositories_are_owner_scoped.py`` enforces that.
"""

from __future__ import annotations

from src.db.repositories.accounts import (
    Credentials,
    ExchangeAccountRepository,
    RiskProfileRepository,
)
from src.db.repositories.base import OwnerScopedRepository, Repository
from src.db.repositories.identity import OwnerRepository, SystemStateRepository
from src.db.repositories.ingestion import (
    ChannelRepository,
    RawMessageRepository,
    RoutingRepository,
)
from src.db.repositories.ops import (
    AuditLogRepository,
    DailyStatRepository,
    IdempotencyRepository,
    NotificationOutboxRepository,
)
from src.db.repositories.trading import (
    ExchangeOrderRepository,
    FillRepository,
    ParsedSignalRepository,
    SignalTargetRepository,
    TradeRepository,
)

__all__ = [
    "AuditLogRepository",
    "ChannelRepository",
    "Credentials",
    "DailyStatRepository",
    "ExchangeAccountRepository",
    "ExchangeOrderRepository",
    "FillRepository",
    "IdempotencyRepository",
    "NotificationOutboxRepository",
    "OwnerRepository",
    "OwnerScopedRepository",
    "ParsedSignalRepository",
    "RawMessageRepository",
    "Repository",
    "RiskProfileRepository",
    "RoutingRepository",
    "SignalTargetRepository",
    "SystemStateRepository",
    "TradeRepository",
]
