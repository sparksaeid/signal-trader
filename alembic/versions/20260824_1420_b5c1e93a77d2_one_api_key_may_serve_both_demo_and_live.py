"""one api key may serve both demo and live

On BingX a single set of credentials trades both environments:
``set_sandbox_mode(True)`` swaps the hostname to ``open-api-vst.bingx.com`` and
the same key trades virtual VST there. Demo and live remain two account *rows*,
because they are two different places -- separate balances, separate positions,
separate order history, and conflating them would corrupt every report -- but
they legitimately share one credential.

The old constraint, ``(owner_id, exchange_code, key_fingerprint)``, forbade
exactly that: an owner with one BingX key could register it for demo *or* for
live and never both, and the second attempt failed on a uniqueness error that
read as though it had caught a duplicate.

Adding ``environment`` keeps the original intent -- the same key still cannot be
added twice for the same environment, under any label -- while allowing the
setup the venue is built for.

Written by hand: alembic's autogenerate does not detect a changed
``UniqueConstraint``, so relying on it here would have produced an empty
migration and a schema that silently disagreed with the models.

Revision ID: b5c1e93a77d2
Revises: a3698367112c
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "b5c1e93a77d2"
down_revision: str | None = "a3698367112c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = "uq_exchange_account_owner_id_exchange_code_key_fingerprint"
NEW = "uq_exchange_account_owner_exchange_env_fingerprint"


def upgrade() -> None:
    op.drop_constraint(OLD, "exchange_account", type_="unique")
    op.create_unique_constraint(
        NEW,
        "exchange_account",
        ["owner_id", "exchange_code", "environment", "key_fingerprint"],
    )


def downgrade() -> None:
    # Narrowing again can fail on real data -- an owner who has since registered
    # the same key for both environments has two rows that the old constraint
    # forbids. That is a true statement about the data rather than a fault in
    # the migration, and it is better to fail loudly here than to delete one of
    # someone's accounts to make a downgrade succeed.
    op.drop_constraint(NEW, "exchange_account", type_="unique")
    op.create_unique_constraint(
        OLD, "exchange_account", ["owner_id", "exchange_code", "key_fingerprint"]
    )
