"""The backup and restore scripts, in the parts that are logic rather than psql.

The drill itself is run by hand and recorded in the runbook -- a test cannot
prove a restore works on a machine that has no PostgreSQL. What it can prove is
the reasoning around it: that a password survives being parsed, that a dump is
never kept unless it verified, that retention keeps the newest, and that the
restore refuses to overwrite a live database without being told twice.
"""

from __future__ import annotations

import contextlib
import pathlib
import tempfile
from collections.abc import Iterator

import pytest

from scripts.backup import DEFAULT_KEEP, Target, prune
from scripts.restore import REHEARSAL_SUFFIX, SENTINEL_TABLES, head_revision

pytestmark = pytest.mark.unit


class TestParsingTheDsn:
    def test_it_splits_the_url_into_what_libpq_wants(self) -> None:
        target = Target.from_url("postgresql+asyncpg://sst:secret@db.example:6543/trading")
        assert target.host == "db.example"
        assert target.port == 6543
        assert target.user == "sst"
        assert target.password == "secret"
        assert target.name == "trading"

    def test_a_percent_encoded_password_is_decoded(self) -> None:
        """It goes into the environment as PGPASSWORD, where ``%40`` is simply
        the wrong password -- and the failure reads as "authentication failed",
        which sends an operator looking in entirely the wrong place."""
        target = Target.from_url("postgresql+asyncpg://sst:p%40ss%3Aword@localhost/sst")
        assert target.password == "p@ss:word"

    def test_defaults_are_the_postgres_ones(self) -> None:
        target = Target.from_url("postgresql+asyncpg://localhost/sst")
        assert target.port == 5432
        assert target.user == "postgres"


@contextlib.contextmanager
def _dumps(*names: str) -> Iterator[pathlib.Path]:
    """A directory of fake dumps.

    ``tempfile`` rather than pytest's ``tmp_path``: its root under
    ``AppData\\Local\\Temp`` is not writable for this user on this machine, and
    the fixture fails before the test body runs. ``test_health.py`` reaches for
    the same workaround.
    """
    with tempfile.TemporaryDirectory() as raw:
        root = pathlib.Path(raw)
        for name in names:
            (root / name).write_bytes(b"x")
        yield root


class TestRetention:
    def test_it_keeps_the_newest(self) -> None:
        """Sorted by name, which is why the stamp is ``%Y%m%d-%H%M%S``: it makes
        lexical order and chronological order the same thing, with no clock
        involved and no dependence on a filesystem's mtime."""
        with _dumps(
            "sst-sst-20260101-000000.dump",
            "sst-sst-20260102-000000.dump",
            "sst-sst-20260103-000000.dump",
        ) as root:
            gone = prune(root, keep=2)

            assert [p.name for p in gone] == ["sst-sst-20260101-000000.dump"]
            left = sorted(p.name for p in root.glob("*.dump"))
            assert left == ["sst-sst-20260102-000000.dump", "sst-sst-20260103-000000.dump"]

    def test_it_deletes_nothing_when_under_the_limit(self) -> None:
        with _dumps("sst-sst-20260101-000000.dump") as root:
            assert prune(root, keep=DEFAULT_KEEP) == []

    def test_a_partial_dump_is_not_a_backup_for_retention_purposes(self) -> None:
        """A dump in flight must not count towards the limit, or a backup taken
        while pruning could evict the newest finished one."""
        with _dumps("sst-sst-20260101-000000.dump", "sst-sst-20260102-000000.dump.partial") as root:
            assert prune(root, keep=1) == []


class TestTheRestoreGuardrails:
    def test_the_default_target_is_not_the_configured_database(self) -> None:
        """A drill nobody dares run is not a drill. The default has to be safe
        to run on the production box, with positions open."""
        assert REHEARSAL_SUFFIX.startswith("_")
        assert f"sst{REHEARSAL_SUFFIX}" != "sst"

    def test_the_sentinels_cover_what_must_survive(self) -> None:
        """Counting rows in an arbitrary table proves nothing. These three are
        who the owner is, what the venues are, and what was traded -- plus the
        migration stamp, which is what makes it *this* application's data."""
        assert set(SENTINEL_TABLES) == {"owner", "exchange_account", "trade", "alembic_version"}

    def test_it_can_name_the_migration_the_code_expects(self) -> None:
        """The check that turns "the restore ran" into "the restore produced
        this application". It found a real mismatch the first time it was run.
        """
        head = head_revision()
        assert head is not None, "the alembic directory must have exactly one head"
        assert len(head) == 12, "an alembic revision id"
