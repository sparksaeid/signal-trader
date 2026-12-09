"""A profile can say whether a signal with no target left may open stop-only.

Revision ID: c9e1f2a3b4d5
Revises: b7c2d4e6f8a1
Created: 2026-12-09 10:00

The default is false: a signal whose every take-profit is already behind the
entry is refused, rather than opened with only a stop. The owner can turn the
option on and take such a trade stop-only.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c9e1f2a3b4d5"
down_revision: str | None = "b7c2d4e6f8a1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "risk_profile",
        sa.Column(
            "enter_without_target",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )


def downgrade() -> None:
    op.drop_column("risk_profile", "enter_without_target")
