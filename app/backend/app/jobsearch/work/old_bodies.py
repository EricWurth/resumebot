"""The background clear of the old page bodies and repeated text (the database plan's W5c, docs/spec/backlog/
database-plan.md). The pass itself is `housekeeping.clear_old_bodies`; this is what decides when it may run, and starts
and stops it, behind a verified backup. (The copy-first and clear passes of Wave 3 that came after it ended with
`js_postings.text`: migration 0196.)

**When.** The minute tick asks (`start_if_due`) and one run goes at a time, as a task of the engine: after the engine
has started and the schema is current (the tick is the engine's own), and only when a verified backup made by this
version's own engine after its migrations ran is in the data folder's `backups/`. The moment the code was installed is
kept as a fact (`FACT`: the version and the first moment an engine of it asked, which is after the migrations); a backup
counts when its name says it was made after that, it is not the update's own (marked in its name, made before the
migration), its `alembic_version` is the code's head, and the copy is whole (unpacked and checked, once). A new version
asks for a new backup. With none, the run makes one with the app's own backup code (`backups.files.write`, checked as it
is made, deleted by no one but the nightly rule) and clears only after it. Without a data folder or a SQLite file,
nothing is cleared.

**Stopping.** `stop` is called as the engine stops: the task is cancelled, and the pass loses nothing (it keeps no
progress; the rows still owed are the work). A run that finds nothing owed ends for the life of the program. When a run
ends having cleared something, Activity says so in one line, with no count.

**Compaction.** `compact` is the owner's one-time VACUUM, run by the update as a command (`cli compact-database`) with
the app stopped. Nothing starts it by itself, and other installs are never compacted: their freed pages are reused."""

import asyncio
import logging
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select

from app import backups, db
from app import settings as app_settings
from app.jobsearch import facts
from app.jobsearch.models import RawPosting
from app.jobsearch.work import day_tally, housekeeping, night_backup
from app.jobsearch.work import hours as night
from app.timeutil import iso_utc, utc_now
from app.trail import service as trail

log = logging.getLogger(__name__)

#: The engine fact that says when this version's code began to run: `<version> <moment>`.
FACT = "old_bodies:installed"
EVENT = "old_bodies_cleared"
#: How long a run that failed waits before the next is tried.
RETRY_AFTER = timedelta(hours=1)

#: The run in this program, whether it went through every row, when it last failed and which backups it has checked:
#: the engine's own memory, never shown.
_running: asyncio.Task | None = None
_finished = False
_failed_at: datetime | None = None
_verified: set[str] = set()
_rejected: set[str] = set()
_stopping = False


def _stopped() -> bool:
    return _stopping


async def installed_at(owner: str, now: datetime) -> datetime:
    """When this version's code began to run (`FACT`): written the first time an engine of this version asks."""
    version = app_settings.VERSION
    async with db.read_session_factory()() as reader:  # the fact is read with no turn: the minute asks every minute
        said = (await facts.get(reader, owner, FACT) or "").split(" ", 1)
    if len(said) == 2 and said[0] == version:
        return datetime.fromisoformat(said[1])
    async with db.session_factory()() as session:
        await facts.put(session, owner, FACT, f"{version} {iso_utc(now)}", now=now)
        await session.commit()
    return now


def _versions_of(database: Path) -> list[str]:
    """The migration revisions a SQLite file says it is at (`alembic_version`); none when it has no such table."""
    import sqlite3

    conn = sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True)
    try:
        return [row[0] for row in conn.execute("SELECT version_num FROM alembic_version")]
    except sqlite3.DatabaseError:
        return []
    finally:
        conn.close()


def _whole(folder: Path, backup: Path) -> bool:
    """Whether a backup unpacks, passes the check a backup is made under and is at the code's migration (its
    `alembic_version` is the head and nothing else); remembered by name once it has been looked at."""
    if backup.name in _verified:
        return True
    if backup.name in _rejected:
        return False
    part = folder / f"{backup.name}.verify.part"
    try:
        backups.files.unpack(backup, part)
        problem = backups.files.base.check_sqlite_file(part)
        versions = [] if problem else _versions_of(part)
    except (backups.files.base.Stop, OSError) as error:
        log.warning("old bodies: the backup %s could not be checked (%s)", backup.name, error)
        return False
    finally:
        part.unlink(missing_ok=True)
    if problem:
        log.warning("old bodies: the backup %s is not sound (%s)", backup.name, problem)
        return False
    if versions != [db.code_head()]:
        log.info("old bodies: the backup %s is of another migration (%s): it does not count", backup.name, versions)
        _rejected.add(backup.name)
        return False
    _verified.add(backup.name)
    return True


def verified_backup_after(folder: Path, since: datetime) -> Path | None:
    """The newest compressed backup in `folder` made after `since` that is whole and is not the update's own (that one
    is made before the migration and does not count), or None."""
    for backup in reversed(backups.files.listed(folder, backups.files.COMPRESSED_NAME)):
        if (backups.files.made_at(backup.name) > since and not backups.files.is_marked(backup.name)
                and _whole(folder, backup)):
            return backup
    return None


def ensure_backup(folder: Path, source: Path, since: datetime) -> Path:
    """A verified backup made after `since`: the one there is, or one made now (checked as it is written, nothing
    deleted). The file it is made from must be at the code's migration, or none is made."""
    found = verified_backup_after(folder, since)
    if found is not None:
        return found
    if _versions_of(source) != [db.code_head()]:
        raise backups.files.base.Stop("the database is not at this version's migration: nothing to clear behind")
    made = backups.files.write(source, folder, utc_now())
    _verified.add(made.name)
    return made


async def owed_count() -> int:
    """How many raw rows still hold an old body or a repeated text (a read on a reader: no turn)."""
    async with db.read_session_factory()() as reader:
        return int(await reader.scalar(select(func.count()).select_from(RawPosting).where(housekeeping._owed())) or 0)


async def start_if_due(owner: str, now: datetime) -> bool:
    """The minute tick's look: start the clear when old bodies or repeated text are still held. Never raises and never
    waits for the run (it is a task of this program). True when it started one."""
    global _running, _finished
    if _stopping or _finished or (_running is not None and not _running.done()):
        return False
    if _failed_at is not None and now - _failed_at < RETRY_AFTER:
        return False
    try:
        await installed_at(owner, now)  # the first look of this version marks it
        if night_backup.folder_and_source() is None:
            return False
        if not await housekeeping.old_bodies_owed():
            _finished = True  # nothing owed ends the looking for the life of the program (deep review 2, item 56)
            return False
    except Exception:
        log.warning("old bodies: the look at whether the clear is due failed; the next minute tries again",
                    exc_info=True)
        return False
    if _running is not None and not _running.done():  # awaited above: a second tick may have started it
        return False
    _running = asyncio.create_task(run(owner))
    return True


async def run(owner: str) -> bool:
    """One run: a verified backup first, then the pass. Never raises. True when the pass went through every row."""
    global _finished, _failed_at
    try:
        found = night_backup.folder_and_source()
        if found is None:
            return False
        folder, source = found
        since = await installed_at(owner, utc_now())
        await asyncio.to_thread(ensure_backup, folder, source, since)
        today = night.day_of(utc_now())
        day_tally.top(today, "bodies:owed", await owed_count())  # for the figure `storage`: what was owed at the start
        cleared = await housekeeping.clear_old_bodies(_stopped)
        if cleared is None:
            return False  # stopped: nothing lost, the next start goes on
        _finished = True
        day_tally.add(night.day_of(utc_now()), "bodies:cleared", cleared[0] + cleared[1])
        if cleared[0] or cleared[1]:
            async with db.session_factory()() as session:
                await trail.record(session, owner, event=EVENT, actor="app", who=trail.APP_WHO,
                                   sentence="The old stored page copies and repeated text were cleared.")
                await session.commit()
            log.info("old bodies: cleared %d bodies and moved %d texts", *cleared)
        return True
    except asyncio.CancelledError:
        raise
    except Exception as error:
        _failed_at = utc_now()
        log.warning("old bodies: the clear stopped (%s); the next try is in an hour", error, exc_info=True)
        return False


async def stop() -> None:
    """Called as the engine stops: end the run now. What it cleared stays cleared, and the next start goes on."""
    global _stopping
    _stopping = True
    try:
        task = _running
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    finally:
        _stopping = False


# --- the owner's one-time compaction ----------------------------------------------------------------------------------


def compact(database: Path) -> str:
    """VACUUM the SQLite file `database` once, for the owner's install only. Run with the engine, the page and the
    runners stopped: it refuses unless `BEGIN EXCLUSIVE` succeeds, unless no old page body is held any more, and
    unless the free disk is at least twice the file. Ends with `quick_check`. Returns a line saying what it did;
    raises `RuntimeError` for a refusal."""
    import shutil
    import sqlite3

    if not database.is_file():
        raise RuntimeError(f"the database file {database} does not exist")
    size = database.stat().st_size
    free = shutil.disk_usage(database.parent).free
    if free < 2 * size:
        raise RuntimeError(f"free disk is {free // 2**20} MB, under twice the {size // 2**20} MB file")
    conn = sqlite3.connect(database, timeout=1, isolation_level=None)
    try:
        try:
            conn.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError:
            raise RuntimeError("something holds the database: stop the engine, page and runners first") from None
        owed = conn.execute("SELECT 1 FROM js_raw_postings WHERE length(body) > 0 LIMIT 1").fetchone()
        conn.execute("ROLLBACK")
        if owed:
            raise RuntimeError("old page bodies are still held: let the clear finish first")
        conn.execute("VACUUM")
        problem = conn.execute("PRAGMA quick_check").fetchone()[0]
        if problem != "ok":
            raise RuntimeError(f"quick_check after the compaction said: {problem}")
    finally:
        conn.close()
    return f"compacted: {size // 2**20} MB to {database.stat().st_size // 2**20} MB, quick_check ok"
