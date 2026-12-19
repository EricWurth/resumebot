#!/usr/bin/env python3
"""Back up the local database into the data folder's backups/ folder, compressed, as the update's backup: only the newest
update backup is kept. Stdlib only; it shares its helpers with lib/localdata.py, and the making, checking, compressing and pruning
of a SQLite backup are lib/backupfile.py's, the same code the app's nightly backup runs.

    SQLite (JOBSEARCH_DATABASE_URL is sqlite+aiosqlite:///...): a copy made by SQLite's own online backup, which is
        consistent while the app is writing (WAL), checked, gzipped, named resumebot-<date>-<time>Z-update.sqlite3.gz (the
        marker tells it from the nightly backups).

    app/backend/.venv/Scripts/python.exe scripts/backup_local.py       one backup now (the release runs it once,
                                                                       before the update)

Run it from the code folder with the app environment's own Python, as above, never `py`: on Windows that is the system
Python, whose SQLite can be one with the WAL-reset bug, and the SQLite copy is made by the Python that runs this (the
safe versions: `sqlite_is_safe` in app/backend/app/setup_cli.py).

The database is the one the data folder's .env names (JOBSEARCH_DATABASE_URL: read here, never printed). The days kept ("Days of backups kept" in Agent Settings) are for the
nightly backups; this script never deletes one. It runs whatever the setting "Back up every night" says: that switch is
for the nightly backup only. Nothing is sent off the computer.

Every backup is checked before it is kept (quick_check and foreign_key_check), is written under a temporary name and moved into place whole, and is readable by this user
only. Only after it is kept are the older update backups (the marked ones) deleted, so one stays, and only if the new one
is at least half the size of the one it replaces; an unmarked backup, the nightly kind, is never touched, and nothing
outside backups/ is. A copy that fails its check
keeps nothing and deletes nothing.

To restore a backup (compressed, or an older plain one): stop the app, then
    app/backend/.venv/Scripts/python.exe scripts/restore_local.py <the backup>
It sets the live database file aside (kept, never deleted) and puts the backup in.

Exit status: 0 backed up, 2 no backup was made (any failure, expected or not; never 1, which the release reads as a go-ahead).
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import backupfile as backups_lib  # noqa: E402  (in lib/, beside localdata)
import localdata as base  # noqa: E402


def backup_once(data_dir: Path, log: Callable[[str], None], now: datetime | None = None) -> int:
    """One backup. Returns the exit status: 0, or a plain Stop for what ends it (the caller says 2)."""
    url = base.database_url(data_dir)
    if not url:
        raise base.Stop(f"{data_dir / '.env'} has no {base.ENV_URL_KEYS[0]}")
    if not base.is_sqlite_url(url):
        raise base.Stop("the database in .env is not a SQLite file: the app's database has been SQLite since 1.183.0, "
                        "and a Postgres one is no longer backed up here (update to 1.188.0 first and run "
                        "`resumebot copy-to-sqlite` there)")
    sqlite_source = base.sqlite_file(url, data_dir)
    backups = data_dir / "backups"
    base.private_dir(backups)
    backups_lib.clear_stale_parts(backups)
    backups_lib.make(sqlite_source, backups, backups_lib.DEFAULT_DAYS, now or datetime.now(UTC), log, marked=True)
    log("RESULT: ok")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="backup_local.py", description=__doc__.split("\n\n")[0])
    parser.add_argument("--data-dir", help="the data folder (default: RESUMEBOT_DATA_DIR, else the user's own data folder, the one `resumebot init` makes)")
    args = parser.parse_args(argv)
    data_dir = Path(args.data_dir) if args.data_dir else base.default_data_dir()
    try:
        return backup_once(data_dir, base.say)
    except base.Stop as stop:
        print(f"Stopped: {stop}", file=sys.stderr)
        return 2
    except Exception as error:  # a locked file, a full disk: the release stops only on 2 or more, never on Python's exit 1
        print(f"Stopped: the backup failed unexpectedly: {type(error).__name__}: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
