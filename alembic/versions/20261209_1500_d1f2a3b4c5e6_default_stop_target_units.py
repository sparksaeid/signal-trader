"""Default stop and target distances, in the venue's own unit.

Revision ID: d1f2a3b4c5e6
Revises: c9e1f2a3b4d5
Created: 2026-12-09 15:00

A signal that carries no stop or no target gets the profile's default. Crypto
venues use percentages (``default_sl_pct`` / ``default_tp_pct``); a broker uses
pips (``default_sl_pips`` / ``default_tp_pips``) and the symbol's own
``pip_size``. The old ``default_tp_pcts`` array stays for the historical ladder
shape but is no longer what a no-target signal uses.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d1f2a3b4c5e6"
down_revision: str | None = "c9e1f2a3b4d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "risk_profile",
        sa.Column(
            "default_tp_pct",
            sa.Numeric(9, 6),
            nullable=False,
            server_default=sa.text("3"),
        ),
    )
    op.add_column(
        "risk_profile",
        sa.Column(
            "default_sl_pips",
            sa.Numeric(10, 6),
            nullable=False,
            server_default=sa.text("20"),
        ),
    )
    op.add_column(
        "risk_profile",
        sa.Column(
            "default_tp_pips",
            sa.Numeric(10, 6),
            nullable=False,
            server_default=sa.text("40"),
        ),
    )


def downgrade() -> None:
    op.drop_column("risk_profile", "default_tp_pips")
    op.drop_column("risk_profile", "default_sl_pips")
    op.drop_column("risk_profile", "default_tp_pct")
