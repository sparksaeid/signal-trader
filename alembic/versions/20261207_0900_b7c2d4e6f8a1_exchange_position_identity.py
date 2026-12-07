"""Exchange position identity for the reconciler.

Revision ID: b7c2d4e6f8a1
Revises: a1b2c3d4e5f6
Create Date: 2026-12-07 09:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "b7c2d4e6f8a1"
down_revision: str | None = "a1b2c3d4e5f6"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "trade",
        sa.Column("exchange_position_id", sa.String(length=64), nullable=True),
    )
    op.create_index(
        "ix_trade_exchange_position",
        "trade",
        ["exchange_account_id", "exchange_position_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_trade_exchange_position", table_name="trade")
    op.drop_column("trade", "exchange_position_id")
