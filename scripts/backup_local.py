#!/usr/bin/env python3
"""Back up the local database into the data folder's backups/ folder, compressed, as the update's backup: only the newest
update backup is kept. Stdlib only; it shares its helpers with lib/localdata.py, and the making, checking, compressing and pruning
of a SQLite backup are lib/backupfile.py's, the same code the app's nightly backup runs.

    SQLite (JOBSEARCH_DATABASE_URL is sqlite+aiosqlite:///...): a copy made by SQLite's own online backup, which is
        consistent while the app is writing (WAL), checked, gzipped, named resumebot-<date>-<time>Z-update.sqlite3.gz (the
        marker tells it from the nightly backups).
    PostgreSQL (a postgresql:// address): a `pg_dump -Fc`, named resumebot-<date>-<time>.dump.

    app/backend/.venv/Scripts/python.exe scripts/backup_local.py       one backup now (the release runs it once,
                                                                       before the update)

Run it from the code folder with the app environment's own Python, as above, never `py`: on Windows that is the system
Python, whose SQLite can be one with the WAL-reset bug, and the SQLite copy is made by the Python that runs this (the
safe versions: `sqlite_is_safe` in app/backend/app/setup_cli.py).

The database is the one the data folder's .env names (JOBSEARCH_DATABASE_URL: read here, never printed, and given to
pg_dump through its environment, not its command line). The days kept ("Days of backups kept" in Agent Settings) are for the
nightly backups; this script never deletes one. It runs whatever the setting "Back up every night" says: that switch is
for the nightly backup only. Nothing is sent off the computer.

Every backup is checked before it is kept (a dump: pg_restore reads its table of contents; a SQLite copy: quick_check
and foreign_key_check), is written under a temporary name and moved into place whole, and is readable by this user
only. Only after it is kept are the older update backups (the marked ones) deleted, so one stays, and only if the new one
is at least half the size of the one it replaces; an unmarked backup, the nightly kind, is never touched, and nothing
outside backups/ is. A copy that fails its check
keeps nothing and deletes nothing.

To restore a backup (compressed, or an older plain one): stop the app, then
    app/backend/.venv/Scripts/python.exe scripts/restore_local.py <the backup>
It sets the live database file aside (kept, never deleted) and puts the backup in.

To restore a dump: stop the app, then
    psql ... -c "DROP SCHEMA public CASCADE; CREATE SCHEMA public;"
    pg_restore --no-owner --no-acl --single-transaction --dbname=<database> <the dump>

Exit status: 0 backed up, 2 no backup was made (any failure, expected or not; never 1, which the release reads as a go-ahead).
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import backupfile as backups_lib  # noqa: E402  (in lib/, beside localdata)
import localdata as base  # noqa: E402


def backup_postgres(data_dir: Path, pg_bin: str | None, backups: Path, log: Callable[[str], None]) -> Path:
    """One pg_dump into `backups`; returns the file. It prunes nothing."""
    target = base.load_target(data_dir)
    pg_dump = base.find_pg_tool("pg_dump", pg_bin, data_dir)
    pg_restore = base.find_pg_tool("pg_restore", pg_bin, data_dir)
    if not pg_dump or not pg_restore:
        raise base.Stop("pg_dump and pg_restore were not found (put PostgreSQL's bin folder on the PATH, or pass --pg-bin)")
    now = datetime.now(UTC)
    name = backups_lib.stamp_name("dump", now)
    part = backups / f"{name}.part"
    started = time.monotonic()
    try:
        done = base.run([pg_dump, "-Fc", "--no-owner", "--no-acl", f"--file={part}"], env=target.env)
        if done.returncode != 0:
            raise base.Stop(f"pg_dump failed on {target.label}: {base.first_line(done.stderr)}")
        base.restrict_to_user(part)
        listing = base.run([pg_restore, "--list", str(part)])
        if listing.returncode != 0 or not listing.stdout.strip():
            raise base.Stop(f"the dump is not a readable archive: {base.first_line(listing.stderr)}")
        os.replace(part, backups / name)
    finally:
        part.unlink(missing_ok=True)
    dump = backups / name  # nothing older is deleted: the days kept are the nightly rule's, never the update's
    log(f"backup: {name}, {base.megabytes(dump.stat().st_size)}, dumped from {target.label} in {time.monotonic() - started:.1f} s")
    log(f"  {backups} holds {len(backups_lib.listed(backups))} backups")
    return dump


def backup_once(data_dir: Path, pg_bin: str | None, log: Callable[[str], None], now: datetime | None = None) -> int:
    """One backup. Returns the exit status: 0, or a plain Stop for what ends it (the caller says 2)."""
    url = base.database_url(data_dir)
    sqlite_source = base.sqlite_file(url, data_dir) if base.is_sqlite_url(url) else None
    if sqlite_source is None:
        base.load_target(data_dir)  # the plain Stop for a missing address, a remote host or a system database
    backups = data_dir / "backups"
    base.private_dir(backups)
    backups_lib.clear_stale_parts(backups)
    if sqlite_source is not None:
        backups_lib.make(sqlite_source, backups, backups_lib.DEFAULT_DAYS, now or datetime.now(UTC), log, marked=True)
    else:
        backup_postgres(data_dir, pg_bin, backups, log)
    log("RESULT: ok")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="backup_local.py", description=__doc__.split("\n\n")[0])
    parser.add_argument("--data-dir", help="the data folder (default: RESUMEBOT_DATA_DIR, else the user's own data folder, the one `resumebot init` makes)")
    parser.add_argument("--pg-bin", help="PostgreSQL's bin folder (pg_dump and pg_restore)")
    args = parser.parse_args(argv)
    data_dir = Path(args.data_dir) if args.data_dir else base.default_data_dir()
    try:
        return backup_once(data_dir, args.pg_bin, base.say)
    except base.Stop as stop:
        print(f"Stopped: {stop}", file=sys.stderr)
        return 2
    except Exception as error:  # a locked file, a full disk: the release stops only on 2 or more, never on Python's exit 1
        print(f"Stopped: the backup failed unexpectedly: {type(error).__name__}: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
