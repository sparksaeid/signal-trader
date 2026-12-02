"""Take a backup, and prove it is a backup.

    uv run python scripts/backup.py                    # dump, verify, prune
    uv run python scripts/backup.py --docker sst-postgres-1
    uv run python scripts/backup.py --list

**A dump that has never been read is not a backup, it is a file.** So this
verifies every dump it writes, by asking ``pg_restore`` to list its table of
contents. That catches a truncated write, a full disk and a dump taken against a
database that was not there -- all of which otherwise present as a plausible
file that fails at the only moment it matters. Finding out at restore time is
finding out too late.

**The dump does not contain ``SST_MASTER_KEY``, and that is the design.** Every
exchange credential in it is encrypted with a key held only in the environment,
which is what makes a stolen dump useless -- and equally makes a restore useless
without the key. Keep a copy somewhere that is not the VPS. Restoring the
database and having lost the key means re-entering every API key by hand, and
that is the good outcome; the bad one is discovering it during an incident.

**Custom format, not plain SQL.** ``-Fc`` is compressed, is restorable
selectively, and can be listed without being applied -- which is what makes the
verification above possible at all.

Runs the same on Windows and on Linux, and on this project it has to: the VPS is
Windows Server, where there is no cron and ``pg_dump`` is not on the PATH unless
somebody put it there. ``--docker`` runs the tools inside a container instead,
which is how a development box that only has PostgreSQL in Docker can rehearse
the very same script the server will run.
"""

from __future__ import annotations

import argparse
import datetime as dt
import pathlib
import shutil
import subprocess
import sys
from dataclasses import dataclass
from urllib.parse import unquote, urlparse

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from src.config.logging import force_utf8_stdio
from src.config.settings import get_settings

#: Kept by default. Two weeks is long enough to notice a corruption that started
#: quietly, and small enough that a 14.5 GB disk does not fill up.
DEFAULT_KEEP = 14
DEFAULT_DIR = pathlib.Path("backups")
STAMP = "%Y%m%d-%H%M%S"


@dataclass(frozen=True, slots=True)
class Target:
    """Where the database is, in the parts the command-line tools want."""

    host: str
    port: int
    user: str
    password: str
    name: str

    @classmethod
    def from_url(cls, url: str) -> Target:
        """Parse the SQLAlchemy DSN into libpq parts.

        The password is percent-decoded: it goes into the environment as
        ``PGPASSWORD``, where a literal ``%40`` would simply be the wrong
        password and the failure would read as "authentication failed".
        """
        parsed = urlparse(url.replace("postgresql+asyncpg://", "postgresql://"))
        return cls(
            host=parsed.hostname or "localhost",
            port=parsed.port or 5432,
            user=unquote(parsed.username or "postgres"),
            password=unquote(parsed.password or ""),
            name=(parsed.path or "/postgres").lstrip("/"),
        )


def _tool(name: str, docker: str | None) -> list[str]:
    """The command prefix for a PostgreSQL client tool.

    Inside a container the database is reachable as ``localhost`` from the
    container's own point of view, so the host argument is rewritten by the
    caller rather than passed through.
    """
    if docker:
        return ["docker", "exec", "-i", docker, name]
    found = shutil.which(name)
    if found is None:
        raise SystemExit(
            f"{name} is not on the PATH.\n"
            "  Windows: install the PostgreSQL client tools and add their bin\\ to PATH,\n"
            "           or pass --docker <container> to run them in the database container."
        )
    return [found]


def _env(target: Target) -> dict[str, str]:
    import os

    return {**os.environ, "PGPASSWORD": target.password}


def _connection_args(target: Target, docker: str | None) -> list[str]:
    host = "localhost" if docker else target.host
    port = "5432" if docker else str(target.port)
    return ["-h", host, "-p", port, "-U", target.user]


def take(target: Target, out_dir: pathlib.Path, *, docker: str | None) -> pathlib.Path:
    """Dump, to a temporary name that is renamed only once it verifies.

    Writing straight to the final name would leave a half-written file looking
    exactly like a good one after a crash or a full disk, and the newest file is
    the one a restore reaches for first.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.UTC).strftime(STAMP)
    final = out_dir / f"sst-{target.name}-{stamp}.dump"
    partial = final.with_suffix(".dump.partial")

    cmd = [
        *_tool("pg_dump", docker),
        *_connection_args(target, docker),
        "-d",
        target.name,
        "-Fc",
        "--no-owner",
        "--no-privileges",
    ]
    print(f"==> pg_dump {target.name} -> {final.name}")
    with partial.open("wb") as sink:
        # S603: the argv is built here from module constants and the DSN in
        # this operator's own .env -- there is no shell and no caller input.
        result = subprocess.run(cmd, stdout=sink, stderr=subprocess.PIPE, env=_env(target))  # noqa: S603
    if result.returncode != 0:
        partial.unlink(missing_ok=True)
        raise SystemExit(f"pg_dump failed:\n{result.stderr.decode(errors='replace')}")

    verify(partial, docker=docker)
    partial.replace(final)
    size_mb = final.stat().st_size / 1_048_576
    print(f"    ok, {size_mb:.2f} MB, verified")
    return final


def verify(dump: pathlib.Path, *, docker: str | None) -> int:
    """Read the dump's table of contents. Returns the number of entries.

    This is the whole difference between a backup and a file that is the right
    size. A truncated dump lists nothing and fails here, loudly, while there is
    still a database to take another one from.
    """
    cmd = [*_tool("pg_restore", docker), "--list"]
    with dump.open("rb") as source:
        result = subprocess.run(cmd, stdin=source, capture_output=True)  # noqa: S603
    if result.returncode != 0:
        raise SystemExit(
            f"{dump.name} is not a readable dump -- refusing to keep it.\n"
            f"{result.stderr.decode(errors='replace')}"
        )
    entries = [line for line in result.stdout.decode(errors="replace").splitlines() if line.strip()]
    tables = sum(1 for line in entries if " TABLE " in line)
    if tables == 0:
        raise SystemExit(f"{dump.name} lists no tables -- that is not this database.")
    return len(entries)


def prune(out_dir: pathlib.Path, keep: int) -> list[pathlib.Path]:
    """Delete all but the newest ``keep`` dumps. Returns what went."""
    dumps = sorted(out_dir.glob("sst-*.dump"), reverse=True)
    doomed = dumps[keep:]
    for path in doomed:
        path.unlink()
        print(f"    pruned {path.name}")
    return doomed


def listing(out_dir: pathlib.Path) -> None:
    dumps = sorted(out_dir.glob("sst-*.dump"), reverse=True)
    if not dumps:
        print(f"No backups in {out_dir.resolve()}")
        return
    print(f"{len(dumps)} backup(s) in {out_dir.resolve()}:")
    for path in dumps:
        stat = path.stat()
        when = dt.datetime.fromtimestamp(stat.st_mtime, dt.UTC).strftime("%Y-%m-%d %H:%M UTC")
        print(f"  {path.name:<44} {stat.st_size / 1_048_576:>8.2f} MB   {when}")


def main() -> int:
    force_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dir", type=pathlib.Path, default=DEFAULT_DIR)
    parser.add_argument("--keep", type=int, default=DEFAULT_KEEP)
    parser.add_argument(
        "--docker",
        metavar="CONTAINER",
        help="run pg_dump/pg_restore inside this container instead of on the host",
    )
    parser.add_argument("--list", action="store_true", help="show existing backups and exit")
    parser.add_argument("--verify", type=pathlib.Path, help="check one dump and exit")
    args = parser.parse_args()

    if args.list:
        listing(args.dir)
        return 0

    if args.verify:
        entries = verify(args.verify, docker=args.docker)
        print(f"{args.verify.name}: readable, {entries} entries")
        return 0

    target = Target.from_url(get_settings().database.url)
    take(target, args.dir, docker=args.docker)
    prune(args.dir, args.keep)
    print()
    print("Reminder: this dump does NOT contain SST_MASTER_KEY.")
    print("Every stored exchange credential in it is undecryptable without that key.")
    print("Keep a copy of it somewhere other than this machine.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
