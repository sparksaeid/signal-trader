"""a model the owner adds is checked before it is trusted

Three nullable columns, no backfill, no default. ``NULL`` means "never checked",
which is exactly what every existing row is on upgrade: not a failure, and not a
tick either. The Mini App draws that third state as a third state.

Revision ID: 7b22819d074d
Revises: 42ee47269967
Create Date: 2026-09-12 08:53:04.074823
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "7b22819d074d"
down_revision: str | None = "42ee47269967"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("llm_provider", sa.Column("last_check_ok", sa.Boolean(), nullable=True))
    op.add_column(
        "llm_provider", sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("llm_provider", sa.Column("last_check_error", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("llm_provider", "last_check_error")
    op.drop_column("llm_provider", "last_checked_at")
    op.drop_column("llm_provider", "last_check_ok")
