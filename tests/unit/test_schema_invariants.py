"""Guards over the schema itself, checked without a database.

Each of these caught, or would have caught, a real defect:

* a JSONB default that rendered as ``NULL`` because ``text()`` read the JSON's
  colons as bind parameters;
* a model module that exists but is never imported, so Alembic never sees it and
  the table silently never gets created;
* a naive timestamp column, which is how daily-limit boundaries drift by a
  timezone.
"""

from __future__ import annotations

import json
import pathlib

import pytest
from sqlalchemy import DateTime
from sqlalchemy.dialects import postgresql

from src.db.models import Base

pytestmark = pytest.mark.unit

MODELS_DIR = pathlib.Path(__file__).resolve().parents[2] / "src" / "db" / "models"


# --------------------------------------------------------------------------
# JSONB defaults
# --------------------------------------------------------------------------


def _jsonb_defaults() -> list[tuple[str, str]]:
    found = []
    for table in Base.metadata.sorted_tables:
        for column in table.columns:
            if not isinstance(column.type, postgresql.JSONB):
                continue
            if column.server_default is None:
                continue
            rendered = str(
                column.server_default.arg.compile(  # type: ignore[union-attr]
                    dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
                )
            )
            found.append((f"{table.name}.{column.name}", rendered))
    return found


def test_there_are_jsonb_defaults_to_check() -> None:
    assert _jsonb_defaults()


@pytest.mark.parametrize("where,rendered", _jsonb_defaults(), ids=lambda v: str(v)[:40])
def test_every_jsonb_default_renders_as_valid_json(where: str, rendered: str) -> None:
    """`text()` treats `:name` as a bind parameter, and JSON is made of colons.

    A compact `{"index":1}` parses as a bind parameter named `1`, renders as the
    literal `NULL`, and produces a server default PostgreSQL rejects at migration
    time -- which is exactly what happened while building this schema.
    """
    assert "NULL" not in rendered, f"{where}: bind-parameter leak in {rendered!r}"
    assert "\\" not in rendered, f"{where}: unresolved escape in {rendered!r}"

    literal = rendered.split("'")[1] if "'" in rendered else rendered
    json.loads(literal)  # raises if the default is not valid JSON


# --------------------------------------------------------------------------
# model registration
# --------------------------------------------------------------------------


def test_every_model_module_is_imported_by_the_package() -> None:
    """An unimported model is a table Alembic will never create."""
    package = (MODELS_DIR / "__init__.py").read_text(encoding="utf-8")
    modules = [p.stem for p in MODELS_DIR.glob("*.py") if p.stem != "__init__"]
    assert modules, "no model modules found -- has the layout moved?"

    missing = [m for m in modules if f"src.db.models.{m}" not in package]
    assert not missing, (
        "these model modules are not imported in src/db/models/__init__.py, so "
        f"their tables would never be migrated: {missing}"
    )


def test_the_expected_tables_all_exist() -> None:
    """Named explicitly, so dropping one is a test failure rather than a silent
    schema change nobody notices until a query fails in production."""
    expected = {
        "owner",
        "owner_defaults",
        "system_state",
        "exchange_account",
        "balance_snapshot",
        "risk_profile",
        "channel",
        "channel_account_routing",
        "raw_message",
        "parsed_signal",
        "signal_target",
        "trade",
        "position_leg",
        "exchange_order",
        "fill",
        "symbol_cache",
        "daily_stat",
        "daily_counter",
        "notification_outbox",
        "audit_log",
        "idempotency_key",
        "bot_dialog_state",
        # The owner's ordered list of models, with their keys encrypted the way
        # an exchange secret is.
        "llm_provider",
        # Multi-tenant access, per-user Telegram sessions and hosted MT5.
        "subscription_plan",
        "subscription",
        "payment",
        "telegram_session",
        "mt5_link",
        "mt5_command",
        "mt5_event",
    }
    assert {t.name for t in Base.metadata.sorted_tables} == expected


# --------------------------------------------------------------------------
# column types
# --------------------------------------------------------------------------


def test_every_timestamp_column_is_timezone_aware() -> None:
    """The reference mixed naive `utcnow()` with aware values and compared them:
    a crash in the best case, a silently wrong daily boundary in the worst."""
    naive = [
        f"{table.name}.{column.name}"
        for table in Base.metadata.sorted_tables
        for column in table.columns
        if isinstance(column.type, DateTime) and not column.type.timezone
    ]
    assert not naive, f"these must be timestamptz: {naive}"


def test_every_owner_scoped_table_indexes_owner_id() -> None:
    """Every read filters on `owner_id`; an unindexed one is a table scan on
    every query."""
    unindexed = []
    for table in Base.metadata.sorted_tables:
        if "owner_id" not in table.columns:
            continue
        column = table.columns["owner_id"]
        # A primary-key column is already indexed -- Postgres builds a unique
        # index to enforce the constraint -- so demanding a second one on
        # `owner_defaults`, whose PK *is* `owner_id`, would buy nothing and cost
        # a write on every update.
        indexed = (
            column.primary_key
            or column.index
            or any("owner_id" in [c.name for c in idx.columns] for idx in table.indexes)
        )
        if not indexed:
            unindexed.append(table.name)
    assert not unindexed, f"owner_id needs an index on: {unindexed}"


def test_money_columns_have_enough_precision() -> None:
    """A quantity rounded to two decimals is wrong for anything priced under a
    cent, which on a perpetuals venue is most of the symbol list."""
    from sqlalchemy import Numeric

    thin = [
        f"{table.name}.{column.name} ({column.type})"
        for table in Base.metadata.sorted_tables
        for column in table.columns
        if isinstance(column.type, Numeric) and (column.type.scale or 0) < 6
    ]
    assert not thin, f"suspiciously low scale for a money column: {thin}"
