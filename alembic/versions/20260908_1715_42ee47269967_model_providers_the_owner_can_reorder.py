"""model providers the owner can reorder

Which model reads the messages was configuration: provider, model name and both
fallbacks lived in environment variables, fixed at startup, editable only by
whoever has the box. Every other credential in this system is changed from the
Mini App; a model key was the one that still needed SSH, and the one most likely
to need changing in a hurry -- Groq refuses roughly one call in twelve from a
sanctioned address at the network edge, and Google geo-checks the API key rather
than the connection, so a proxy does not reliably rescue Gemini either.

This is that list as rows, in an order the owner sets. The key is encrypted the
way an exchange secret is, under the same master key, with the row and key
version bound in as AAD and a separate prefix so a ciphertext cannot be moved
between the two tables. No endpoint returns it; the fingerprint is what the
screen shows.

Nothing is seeded. An empty table means "use the configured default", which is
what a fresh install parses with before anybody opens the settings screen, and
what an owner who deletes every row gets back.

Revision ID: 42ee47269967
Revises: b4c71a2f8e35
Create Date: 2026-09-08 17:15:01.259018
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "42ee47269967"
down_revision: str | None = "b4c71a2f8e35"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "llm_provider",
        sa.Column("label", sa.String(length=120), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("base_url", sa.String(length=256), nullable=True),
        sa.Column("api_key_ct", sa.LargeBinary(), nullable=True),
        sa.Column("key_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("key_fingerprint", sa.String(length=32), nullable=True),
        sa.Column("priority", sa.Integer(), server_default=sa.text("100"), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("owner_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "priority >= 0", name=op.f("ck_llm_provider_ck_llm_provider_priority_non_negative")
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["owner.id"],
            name=op.f("fk_llm_provider_owner_id_owner"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_llm_provider")),
        sa.UniqueConstraint("owner_id", "provider", "model", name="uq_llm_provider_owner_model"),
    )
    op.create_index(op.f("ix_llm_provider_owner_id"), "llm_provider", ["owner_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_llm_provider_owner_id"), table_name="llm_provider")
    op.drop_table("llm_provider")
