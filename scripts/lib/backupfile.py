"""The one implementation of a backup of the local database: making it, checking it, compressing it, pruning the old ones
and reading one back. Stdlib only. The engine's nightly backup (`app/backend/app/backups.py`), the update's backup
(`scripts/backup_local.py`) and the restore (`scripts/restore_local.py`) all use it, so there is nothing to keep equal.

A backup is SQLite's own online backup of the database (consistent while the app writes: it reads a snapshot, and WAL
lets the writers go on), checked with quick_check and foreign_key_check before anything is kept, compressed with gzip,
written under a temporary name and moved into place when whole. It lives in the data folder's `backups/` and nowhere
else, named `resumebot-<date>-<time>Z.sqlite3.gz` (the moment it was made, in UTC).

Two rules keep them. The update's backup (made by `scripts/backup_local.py` before a release changes anything) is marked
in its name, `resumebot-<stamp>-update.sqlite3.gz`, and only the newest marked one is kept: it is for a rollback, and a
second update replaces it. The nightly backups are unmarked and keep the days kept. Each rule's prune touches only its
own kind: the nightly prune never deletes a marked backup, the update prune never an unmarked one. Both prune only after
the new backup is whole (`write` checked it) and not under half the size of the one it would replace, never leave an
install with no backup, and touch only names the app writes.

Older kinds still lie in `backups/` and are still found, restored and pruned: a plain `resumebot-<stamp>.sqlite3` and a
PostgreSQL `resumebot-<stamp>.dump`. Nightly pruning removes every unmarked backup in `backups/` whose name says it is older than the days kept, of any kind,
never the one just made, and touches nothing outside `backups/`.

gzip, not lzma: measured 2026-11-22 on a 160 MB database of ordinary text, gzip (level 6) made 73 MB in 4.9 s and lzma
(preset 6) 51 MB in 87 s, eighteen times slower for a file under a third smaller; the backup runs on the user's own
machine while they may be using it.
"""

from __future__ import annotations

import gzip
import os
import re
import shutil
import sqlite3
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import localdata as base

#: The days of backups kept when the user has saved none (the schema's `backup_days_kept` default; a test keeps the two
#: equal).
DEFAULT_DAYS = 7
#: gzip's level: the usual one. A higher level costs time for a few percent.
LEVEL = 6
CHUNK = 1 << 20

#: The marker the update's backup carries in its name, between the stamp and the extension.
MARK = "-update"
COMPRESSED_NAME = re.compile(r"resumebot-\d{8}-\d{6}Z?(?:-update)?\.sqlite3\.gz")
SQLITE_NAME = re.compile(r"resumebot-\d{8}-\d{6}Z?\.sqlite3")
DUMP_NAME = re.compile(r"resumebot-\d{8}-\d{6}Z?\.dump")
#: Every kind the app or its older scripts made. A backup's name carries the moment it was made in UTC, marked by the Z;
#: backups made before that were named by the machine's local clock, with no Z.
KINDS = (COMPRESSED_NAME, SQLITE_NAME, DUMP_NAME)
_STAMP = re.compile(r"resumebot-(\d{8}-\d{6})(Z?)(?:-update)?\.")


def stamp_name(kind: str = "sqlite3.gz", now: datetime | None = None, marked: bool = False) -> str:
    """The name of a backup of `kind` ("sqlite3.gz", "sqlite3" or "dump") made at `now` (default: now), stamped in UTC;
    `marked` is the update's backup (`MARK` before the extension)."""
    return f"resumebot-{(now or datetime.now(UTC)).astimezone(UTC):%Y%m%d-%H%M%S}Z{MARK if marked else ''}.{kind}"


def is_marked(name: str) -> bool:
    """Whether `name` is an update's backup."""
    return is_backup(name) and re.search(rf"{MARK}\.[a-z0-9.]+$", name) is not None


def made_at(name: str) -> datetime:
    """The instant a backup's name says it was made: UTC for a name with the Z, the machine's local clock for an older
    one. A name that carries no stamp sorts first."""
    found = _STAMP.match(name)
    if not found:
        return datetime.min.replace(tzinfo=UTC)
    naive = datetime.strptime(found.group(1), "%Y%m%d-%H%M%S")
    return naive.replace(tzinfo=UTC) if found.group(2) else naive.astimezone()


def is_backup(name: str) -> bool:
    return any(kind.fullmatch(name) for kind in KINDS)


def listed(folder: Path, *kinds: re.Pattern[str]) -> list[Path]:
    """The backups in `folder` of the given kinds (all kinds by default), oldest first by the moment each name says."""
    if not folder.is_dir():
        return []
    wanted = kinds or KINDS
    found = [p for p in folder.iterdir() if p.is_file() and any(k.fullmatch(p.name) for k in wanted)]
    return sorted(found, key=lambda p: (made_at(p.name), p.name))


def _too_small(new: Path | None, doomed: list[Path]) -> bool:
    """Whether the new backup is under half the size of the newest compressed one that would go: a sign the new copy is
    wrong, so nothing is deleted on its account."""
    if new is None:
        return False
    older = [p for p in doomed if p.name.endswith(".gz")]
    return bool(older) and new.stat().st_size * 2 < older[-1].stat().st_size


def _delete(folder: Path, doomed: list[Path], keep: Path | None) -> list[Path]:
    """Delete `doomed` (oldest first) unless that would leave the folder with no backup or the new backup `keep` is under
    half the size of the one it outlives. Returns what it deleted."""
    if not doomed or _too_small(keep, doomed):
        return []
    remaining = [p for p in listed(folder) if p not in doomed]
    if not remaining:
        return []
    for old in doomed:
        old.unlink()
    return doomed


def prune(folder: Path, days: int, now: datetime, keep: Path | None = None) -> list[Path]:
    """The nightly rule: delete every unmarked backup in `folder`, of any kind, whose name says it was made more than
    `days` days before `now`, never `keep` (the one just made) and never a marked one (the update's). Deletes nothing when
    `keep` is under half the size of the newest of them, and never the folder's last backup. Returns what it deleted.
    Nothing but backup-named files in `folder` is touched."""
    cutoff = now - timedelta(days=days)
    doomed = [p for p in listed(folder) if not is_marked(p.name) and (keep is None or p.name != keep.name) and made_at(p.name) < cutoff]
    return _delete(folder, doomed, keep)


def prune_update(folder: Path, new: Path) -> list[Path]:
    """The update rule: delete the marked backups in `folder` that are older than `new` (the update's backup just made),
    so only the newest stays. Never an unmarked one, and the same guards as `prune`."""
    doomed = [p for p in listed(folder) if is_marked(p.name) and p.name != new.name and made_at(p.name) <= made_at(new.name)]
    return _delete(folder, doomed, new)


def copy_sqlite(source: Path, part: Path) -> None:
    """Copy the database file `source` to `part` with SQLite's online backup (consistent while the app writes, WAL
    included), leaving `part` a single file in the rollback-journal mode, so no -wal or -shm lies beside it."""
    if not source.is_file():
        raise base.Stop(f"the database file {source} does not exist")
    src = sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True, timeout=30)
    try:
        dest = sqlite3.connect(part)
        try:
            src.backup(dest)
            dest.execute("PRAGMA journal_mode=DELETE")
        finally:
            dest.close()
    finally:
        src.close()


def compress(plain: Path, packed: Path) -> None:
    with plain.open("rb") as reading, gzip.open(packed, "wb", compresslevel=LEVEL) as writing:
        shutil.copyfileobj(reading, writing, CHUNK)


def unpack(backup: Path, dest: Path) -> None:
    """The database file a backup holds, written to `dest`: a compressed one is decompressed (its checksum is read in
    full, so a damaged file fails here), a plain one is copied."""
    try:
        if backup.name.endswith(".gz"):
            with gzip.open(backup, "rb") as reading, dest.open("wb") as writing:
                shutil.copyfileobj(reading, writing, CHUNK)
        else:
            shutil.copyfile(backup, dest)
    except (OSError, EOFError) as error:
        raise base.Stop(f"the backup {backup.name} cannot be read: {error}") from None


def clear_stale_parts(folder: Path, now_seconds: float | None = None) -> None:
    """Remove temporary files a run that was killed left behind (an hour old or more)."""
    now_seconds = time.time() if now_seconds is None else now_seconds
    for stale in folder.glob("*.part"):
        try:
            if now_seconds - stale.stat().st_mtime > 3600:
                stale.unlink(missing_ok=True)
        except OSError:
            pass


def write(source: Path, backups: Path, now: datetime, marked: bool = False) -> Path:
    """One backup of the SQLite database `source` into `backups`: the copy is made by SQLite's online backup, checked
    (quick_check and foreign_key_check), compressed under a temporary name and moved into place when whole. Raises Stop,
    keeping nothing, when it cannot be made or fails its check. Deletes nothing. `marked` names it as the update's backup. Returns the file."""
    base.private_dir(backups)
    clear_stale_parts(backups)
    name = stamp_name("sqlite3.gz", now, marked)
    plain = backups / f"{name}.plain.part"
    packed = backups / f"{name}.part"
    try:
        try:
            copy_sqlite(source, plain)
        except sqlite3.Error as error:
            raise base.Stop(f"the SQLite backup of {source.name} failed: {error}") from None
        problem = base.check_sqlite_file(plain)
        if problem:
            raise base.Stop(f"the copy of {source.name} is not sound ({problem}), so it was not kept")
        try:
            compress(plain, packed)
        except OSError as error:
            raise base.Stop(f"the backup could not be compressed: {error.strerror or error}") from None
        base.restrict_to_user(packed)
        os.replace(packed, backups / name)
    finally:
        plain.unlink(missing_ok=True)
        packed.unlink(missing_ok=True)
    return backups / name


def make(source: Path, backups: Path, days: int, now: datetime, log: Callable[[str], None], marked: bool = False) -> Path:
    """`write` one backup, and only then prune: the update's (`marked`) keeps only its newest, the nightly one keeps the
    last `days` days (never the new one either way): a copy that fails its check keeps nothing and deletes nothing.
    Returns the file."""
    started = time.monotonic()
    backup = write(source, backups, now, marked)
    if marked:
        gone = prune_update(backups, backup)
        rule = "only the newest update backup is kept"
    else:
        gone = prune(backups, days, now, keep=backup)
        rule = f"the last {days} days are kept"
    log(f"backup: {backup.name}, {base.megabytes(backup.stat().st_size)}, made from {source.name} in {time.monotonic() - started:.1f} s")
    log(f"  {backups} holds {len(listed(backups))} backups ({rule}; {len(gone)} older deleted)")
    return backup


def days_kept(database: Path) -> int:
    """The days of backups kept that the user saved (`backup_days_kept` of the newest Settings version), read from the
    database read-only; `DEFAULT_DAYS` when none is saved, the file or the table cannot be read, or the value is not a
    whole number of at least one."""
    import json

    try:
        conn = sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True, timeout=30)
    except sqlite3.Error:
        return DEFAULT_DAYS
    try:
        row = conn.execute("SELECT data FROM profile_versions WHERE kind = 'settings' ORDER BY saved_at DESC, version DESC LIMIT 1").fetchone()
        stored = json.loads(row[0]) if row and isinstance(row[0], str) else (row[0] if row else None)
    except (sqlite3.Error, ValueError):
        return DEFAULT_DAYS
    finally:
        conn.close()
    value = stored.get("backup_days_kept") if isinstance(stored, dict) else None
    whole = isinstance(value, int | float) and not isinstance(value, bool) and value >= 1 and value == int(value)
    return int(value) if whole else DEFAULT_DAYS
