"""notification preferences on owner defaults

A list of the notification kinds the owner has switched off. Muted rather than
wanted, so a kind added in a later version is delivered by default -- the other
way round, every new alert would arrive silenced for everyone already running
and nobody would learn it existed.

The default is an empty list, so an existing owner keeps receiving exactly what
they received before this ran.

Revision ID: e6fec3e8e619
Revises: 23ca512cd253
Create Date: 2026-09-04 19:08:46.974909
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e6fec3e8e619"
down_revision: str | None = "23ca512cd253"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "owner_defaults",
        sa.Column(
            "muted_notifications",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("owner_defaults", "muted_notifications")
