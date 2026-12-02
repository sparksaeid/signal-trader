"""A user's Telegram account connection.

The session string is a full account credential. It is stored as AES-GCM
ciphertext bound to the owner and the session row, and it is never selected into
an API response. A revoked row is retained for its history but its ciphertext is
not used again.
"""

from __future__ import annotations

import datetime as dt

from sqlalchemy import (
    Boolean,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base, IdMixin, OwnerScopedMixin, TimestampMixin
from src.db.types import Timestamp, enum_column
from src.domain.enums import TelegramSessionStatus


class TelegramSession(Base, IdMixin, OwnerScopedMixin, TimestampMixin):
    """One live Telethon session per user, or its revocation record.

    The partial unique index is the structural answer to "two listeners on one
    account": a second CONNECTED row cannot exist. The status is an enum so a
    pending login, a broken session and a revoked one are distinguishable in the
    UI without guessing from error text.
    """

    __tablename__ = "telegram_session"
    __table_args__ = (
        Index(
            "uq_telegram_session_one_live_per_owner",
            "owner_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'connected', 'error')"),
        ),
        Index("ix_telegram_session_status", "status"),
    )

    phone: Mapped[str] = mapped_column(String(32), nullable=False)
    session_ct: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    key_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    status: Mapped[TelegramSessionStatus] = mapped_column(
        enum_column(TelegramSessionStatus, name="telegram_session_status"),
        nullable=False,
        default=TelegramSessionStatus.PENDING,
        server_default=TelegramSessionStatus.PENDING.value,
    )
    is_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    last_error: Mapped[str | None] = mapped_column(Text)
    connected_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    last_seen_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    revoked_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
