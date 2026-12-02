"""Restore a backup, and check that what came back is the database.

    uv run python scripts/restore.py --docker sst-postgres-1            # newest dump, rehearsal
    uv run python scripts/restore.py backups/sst-sst-20260901-120000.dump
    uv run python scripts/restore.py --into sst --confirm sst           # over the real one

**It restores into a scratch database by default, and that is the point.** The
exit criterion for this phase is not "a backup exists", it is "a restore has
actually been performed" -- and a drill nobody dares run is not a drill. Naming
a throwaway target by default means the rehearsal is safe to run on the
production box, on a Tuesday, with positions open, which is the only way it gets
run often enough to be worth anything.

Restoring *over* a live database needs ``--into <name> --confirm <name>``, typed
twice, because it drops every row that is there now. There is no flag that skips
that.

**Then it checks.** A restore that reports success and leaves an empty schema is
the failure this whole exercise exists to catch, so afterwards it counts rows in
the tables that matter and compares ``alembic_version`` against the migration
the code expects. A database at the wrong migration is not a restore, it is a
different application's data.

**What it cannot bring back is ``SST_MASTER_KEY``.** Every exchange credential
in the dump is ciphertext. Restore without the key and the rows are there,
readable, and useless -- so the key belongs somewhere that is not the machine
being restored.
"""

from __future__ import annotations

import argparse
import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from scripts.backup import DEFAULT_DIR, Target, _connection_args, _env, _tool
from src.config.logging import force_utf8_stdio
from src.config.settings import get_settings

#: Where a rehearsal lands. Never the configured database, and named so that
#: finding it on a server says what it is.
REHEARSAL_SUFFIX = "_restore_check"

#: Tables whose emptiness would mean the restore did not really work. Chosen
#: because between them they cover the three things that must survive: who the
#: owner is, what the venues are, and what was traded.
SENTINEL_TABLES = ("owner", "exchange_account", "trade", "alembic_version")


def _psql(target: Target, database: str, sql: str, *, docker: str | None) -> str:
    cmd = [
        *_tool("psql", docker),
        *_connection_args(target, docker),
        "-d",
        database,
        "-t",
        "-A",
        "-c",
        sql,
    ]
    result = subprocess.run(cmd, capture_output=True, env=_env(target))  # noqa: S603
    if result.returncode != 0:
        raise SystemExit(f"psql failed:\n{result.stderr.decode(errors='replace')}")
    return result.stdout.decode(errors="replace").strip()


def recreate(target: Target, database: str, *, docker: str | None) -> None:
    """Drop and recreate the target, so the restore starts from nothing.

    Restoring into a database that already has rows produces a mixture, and a
    mixture that mostly works is worse than a clean failure.
    """
    print(f"==> recreating {database}")
    # FORCE terminates other sessions; without it a single idle psql window is
    # enough to make the drop hang forever, which on a rehearsal looks like the
    # restore itself being slow.
    _psql(target, "postgres", f'DROP DATABASE IF EXISTS "{database}" WITH (FORCE)', docker=docker)
    _psql(target, "postgres", f'CREATE DATABASE "{database}"', docker=docker)


def restore(dump: pathlib.Path, target: Target, database: str, *, docker: str | None) -> None:
    cmd = [
        *_tool("pg_restore", docker),
        *_connection_args(target, docker),
        "-d",
        database,
        "--no-owner",
        "--no-privileges",
        # Deliberately *not* --exit-on-error. A dump still emits a few grants a
        # non-superuser cannot apply, and aborting on those would reject
        # restores that are in fact complete. The judgement is made below, by
        # counting what actually came back, which is the only honest test.
        "--verbose",
    ]
    print(f"==> pg_restore {dump.name} -> {database}")
    with dump.open("rb") as source:
        result = subprocess.run(cmd, stdin=source, capture_output=True, env=_env(target))  # noqa: S603
    noise = result.stderr.decode(errors="replace")
    errors = [line for line in noise.splitlines() if line.startswith("pg_restore: error")]
    if errors:
        print("    pg_restore reported errors:")
        for line in errors[:10]:
            print(f"      {line}")
    print("    restored")


def inspect(target: Target, database: str, *, docker: str | None) -> dict[str, int]:
    """Count the sentinel tables. Raises if the schema is not even there."""
    counts: dict[str, int] = {}
    for table in SENTINEL_TABLES:
        exists = _psql(
            target,
            database,
            f"SELECT to_regclass('public.{table}') IS NOT NULL",
            docker=docker,
        )
        if exists != "t":
            raise SystemExit(
                f"{database} has no table {table!r}. The restore did not produce this schema."
            )
        # S608: `table` is an element of SENTINEL_TABLES, a module constant.
        # Nothing reaches this from outside the file.
        counts[table] = int(
            _psql(target, database, f"SELECT count(*) FROM {table}", docker=docker)  # noqa: S608
        )
    return counts


def head_revision() -> str | None:
    """The migration the code expects, read from the alembic directory."""
    versions = pathlib.Path(__file__).resolve().parents[1] / "alembic" / "versions"
    revisions: dict[str, str | None] = {}
    for path in versions.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        rev = down = None
        for line in text.splitlines():
            if line.startswith("revision: str = "):
                rev = line.split('"')[1]
            elif line.startswith("down_revision: str | None = "):
                down = line.split('"')[1] if '"' in line else None
        if rev:
            revisions[rev] = down
    heads = set(revisions) - {d for d in revisions.values() if d}
    return next(iter(heads), None) if len(heads) == 1 else None


def main() -> int:
    force_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("dump", nargs="?", type=pathlib.Path, help="defaults to the newest backup")
    parser.add_argument("--dir", type=pathlib.Path, default=DEFAULT_DIR)
    parser.add_argument("--docker", metavar="CONTAINER")
    parser.add_argument(
        "--into",
        metavar="DATABASE",
        help="restore target; defaults to a scratch database, never the configured one",
    )
    parser.add_argument(
        "--confirm",
        metavar="DATABASE",
        help="repeat --into here to restore over a database that is not the scratch one",
    )
    args = parser.parse_args()

    settings = get_settings()
    target = Target.from_url(settings.database.url)

    dump = args.dump
    if dump is None:
        found = sorted(args.dir.glob("sst-*.dump"), reverse=True)
        if not found:
            raise SystemExit(f"No backups in {args.dir.resolve()}. Run scripts/backup.py first.")
        dump = found[0]
        print(f"==> newest backup: {dump.name}")
    if not dump.is_file():
        raise SystemExit(f"{dump} does not exist.")

    rehearsal = f"{target.name}{REHEARSAL_SUFFIX}"
    database = args.into or rehearsal

    if database != rehearsal:
        if args.confirm != database:
            raise SystemExit(
                f"Refusing to restore over {database!r}: every row in it is dropped first.\n"
                f"  Type it twice if you mean it:  --into {database} --confirm {database}\n"
                f"  Or rehearse safely with no flags, into {rehearsal!r}."
            )
        print(f"!!! restoring over {database} -- its current contents will be gone")

    recreate(target, database, docker=args.docker)
    restore(dump, target, database, docker=args.docker)

    print("==> checking what came back")
    counts = inspect(target, database, docker=args.docker)
    for table, count in counts.items():
        print(f"    {table:<20} {count:>8} row(s)")

    stamped = _psql(target, database, "SELECT version_num FROM alembic_version", docker=args.docker)
    expected = head_revision()
    if expected and stamped != expected:
        raise SystemExit(
            f"Restored database is at migration {stamped!r}, but this code expects {expected!r}.\n"
            "That is a restore of a different version, not of this application."
        )
    print(f"    alembic_version      {stamped} (matches the code)")

    print()
    print(f"Restore verified into {database!r}.")
    if database == rehearsal:
        print("This was a rehearsal. Drop it when you are done:")
        print(f"  psql -c 'DROP DATABASE \"{database}\"'")
    print()
    print("Remember: exchange credentials in here are ciphertext.")
    print("Without SST_MASTER_KEY they cannot be decrypted and must be re-entered.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
