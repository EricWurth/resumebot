"""The nightly backup (docs/PRD.md path 17.11): after the day's last ticked block, once everything has stopped, one
compressed backup of the database in the data folder's `backups/`, and every nightly backup older than the days kept
deleted (an update's backup, marked in its name, is not the nightly's to delete). The two
settings are the owner's (Agent Settings, "Backups": `Settings.backup_nightly`, `Settings.backup_days_kept`); a change
reaches the next backup, because each one reads them when it starts.

**When.** The order of the work is the process `playbooks/jobsearch/nightly_backup.bpmn` (write the backup, prune the
old ones, say so in Activity); this module only decides when that process is started, and the minute tick asks
(`start_if_due`). It is started once for each day (a night is one calendar day, the owner, 2026-11-28), at the first
moment after the end of the day's last ticked block (of the grids of the missions that read the network; midnight when
the block runs on to it, the day's end when no hour of it is ticked) at which nothing is working: no mission run is
open, no runner is working, no hand-out is held, no packet is being written, no browser item is leased, no code-first
worker is on a turn and no work-queue handler is running. The backup is local work, so it is exempt from the rule that
nothing scheduled runs outside ticked hours. The day's work may run past the end of the block; the backup then waits
for it, and if a later day's last block ends first, it covers the latest. The day it covers is kept as a fact
(`FACT`), so a restart does not make a second one and a computer that was asleep through the block makes the backup
when it wakes. With the switch off nothing is started (the update's backup, `scripts/backup_local.py`, is made
whatever it says).

**The deadline (the owner, 2026-12-05: "backup by 23:30").** Work that ticks every hour (the catch-up, Research
employers, Analyse the finds) can keep the backup blocked for days. So when the day's last ticked block ended by 23:30
(`DEADLINE`, the owner's zone) and the backup is still blocked, from 23:30 until 00:30 the next day nothing new that
the schedule starts for Research employers or Analyse the finds begins (`holding`, read by `work/schedule_gate`; the
engine's memory only, never a fact), the work in flight is not cut, and what the owner started is not asked. From
23:45 (`FORCE_AFTER` later) the backup is made even though something is working: SQLite's online backup is safe
beside writers (see How), and the line that says so names what was working. The hold lifts when the backup is made or
fails and never lasts past 00:30. A day whose last block runs past 23:30 is unchanged. It is code, not a setting.

**How.** The making is `scripts/lib/backupfile.py`, the same code the update's backup and the restore use
(`app.backups`): SQLite's online backup reads a snapshot and WAL lets the writers go on, so no write lock is held while
it runs; the process's steps open no session of the writer's until the one that records the backup in Activity. A
backup that fails is logged and tried again an hour later (`RETRY_AFTER`), and the night stays uncovered until one is
made."""

import asyncio
import logging
import time
import uuid
from datetime import date, datetime, timedelta
from datetime import time as clock_time
from pathlib import Path

from process_engine.errors import ActionError
from process_engine.models import COMPLETED, RUNNING, WAITING, ProcHistory, ProcInstance
from process_engine.registry import actions as registry
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import backups, db
from app import settings as app_settings
from app.agents import roster
from app.jobsearch import facts, process
from app.jobsearch.missions.record import IMPORT
from app.jobsearch.models import BrowserItem, HandOut, MissionRun, Packet
from app.jobsearch.profile import store as profile_store
from app.jobsearch.profile.schema import Settings
from app.jobsearch.states import BrowserState
from app.jobsearch.work import day_tally, schedule_gate, stuck
from app.jobsearch.work import hours as night
from app.models.agent import AgentRunner, RunnerState
from app.timeutil import iso_utc, utc_now
from app.trail import service as trail

log = logging.getLogger(__name__)

#: The engine fact that holds the day the last backup covered: `day:<the owner's date>`.
FACT = "night_backup:covered"
#: How long a backup that failed waits before it is tried again.
RETRY_AFTER = timedelta(hours=1)
#: When the backup should be made by, on the owner's clock; how long after it a blocked backup is made anyway; the most
#: a look holds the new scheduled research and analysis for (it renews each minute); the window ends this long after
#: the deadline's hour: 00:30 the next day.
DEADLINE = clock_time(23, 30)
FORCE_AFTER = timedelta(minutes=15)
HOLD_FOR = timedelta(minutes=60)
WINDOW_LENGTH = timedelta(hours=1)
#: The missions whose new scheduled work the hold stops.
HELD_MISSIONS: frozenset[str] = schedule_gate.BACKUP_HELD
EVENT = "backup_made"
SOURCE = "backend/app/jobsearch/work/night_backup.py"


def _monotonic() -> float:
    """The clock the write step is timed with (a test replaces it)."""
    return time.monotonic()


#: The backup being made in this program, and when the last one failed: the engine's own memory, never shown.
_running: asyncio.Task | None = None
_failed_at: datetime | None = None
#: Until when new scheduled research and analysis is held for the deadline: the engine's own memory, never shown.
_hold_until: datetime | None = None


def holding(now: datetime) -> bool:
    """Whether the schedule starts no new Research employers or Analyse the finds work now, for the backup's deadline
    (`work/schedule_gate` asks). Memory only: the minute look sets it while the backup is blocked in the window."""
    return _hold_until is not None and now < _hold_until


def deadline_window(s: Settings, key: str) -> tuple[datetime, datetime] | None:
    """The window of the deadline for the day `key`: from its 23:30 to 00:30 after, on the owner's clock. None when the
    day's last ticked block ends after 23:30 (the backup is then made at the block's end, as ever)."""
    day = date.fromisoformat(key.removeprefix("day:"))
    start = night.wall_moment(day, DEADLINE, night.owner_zone())
    if day_ends(s, day) > start:
        return None
    return start, start + WINDOW_LENGTH


def day_ends(s: Settings, day: date) -> datetime:
    """When the owner's calendar day `day` is done for the backup (the owner, 2026-11-28: "it should run at the end of
    the last block of the day. Even if thats midnight."): the end of its last ticked block of the grids of the missions
    that read the network (`hours.DAY`), the day's own end when a block runs on to midnight, and the day's end for a day
    with no ticked hour (the backup is local work and runs then)."""
    return night.last_block_end(s, night.DAY, day) or night.day_end(day)


def night_key(s: Settings, now: datetime) -> str | None:
    """The day whose backup is due at `now`: the newest owner's day whose last ticked block has ended, as `day:<date>`.
    None when neither today's nor yesterday's has (a day's blocks end before the next day's begins)."""
    today = night.day_of(now)
    for day in (today, today - timedelta(days=1)):
        if day_ends(s, day) <= now:
            return f"day:{day.isoformat()}"
    return None


#: The names `blocker` gives, in the order it looks.
BLOCKERS = ("runner_working", "hand_out_held", "mission_run_open", "packet_writing", "browser_item_leased",
            "code_turn_open", "queue_handler_running")
#: How long the backup may have been due before the line about what holds it is a warning (a visibility line only).
WARN_AFTER = timedelta(hours=3)
#: At most one such line an hour.
LOG_EVERY = timedelta(hours=1)
#: When the line about a blocked backup was last written: the engine's own memory, never shown.
_blocked_logged_at: datetime | None = None


def _hours(since: datetime | None, now: datetime) -> str:
    return f" for {max((now - since).total_seconds(), 0) / 3600:.1f} h" if since is not None else ""


async def _claude_blocker(session: AsyncSession, owner: str, now: datetime) -> str | None:
    """What a Claude session is doing: a runner that is heard from is working, or a hand-out is held for a session.
    Only Claude sessions write the transcripts the day's cost row reads."""
    live = await roster.live_for(session, owner)
    runners = (await session.scalars(select(AgentRunner).where(
        AgentRunner.owner == owner, AgentRunner.state == RunnerState.working, AgentRunner.seen_at >= now - live))).all()
    if runners:
        return f"runner_working x{len(runners)}{_hours(min(r.since for r in runners), now)}"
    held = await session.scalar(select(func.count()).select_from(HandOut).where(
        HandOut.owner == owner, HandOut.lease_until > now))
    return f"hand_out_held x{held}" if held else None


async def claude_idle(session: AsyncSession, owner: str, now: datetime) -> bool:
    """Whether no Claude session is writing: no runner is working and no hand-out is held. The day's cost row waits for
    this alone (a leased browser item, a code turn or a queue handler writes no transcript)."""
    return await _claude_blocker(session, owner, now) is None


async def _open_runs(session: AsyncSession, owner: str, now: datetime) -> list[datetime]:
    """When each mission run that is open and working was started. A run the app started after an import (the
    catch-up) is not working when it has shown no sign for the owner's `silent_run_minutes` (the sweep's measure of
    stuck): it waits, for its boards' next pass or for Claude, and its process has not moved. Its last sign is the
    later of its start and the last move of its process; its research is a runner or a hand-out while it is working,
    which hold the backup before this does. Any other run is open until it is closed (found 2026-12-04: three
    catch-ups open for 22 hours held the backup for two nights)."""
    rows = (await session.execute(select(MissionRun.started_at, MissionRun.started_by, MissionRun.started).where(
        MissionRun.owner == owner, MissionRun.outcome == "running"))).all()
    silent = timedelta(minutes=(await profile_store.current(session, owner)).settings.silent_run_minutes)
    open_runs: list[datetime] = []
    for started_at, started_by, started in rows:
        if started_by == IMPORT and await _last_sign(session, started_at, started) < now - silent:
            continue
        open_runs.append(started_at)
    return open_runs


async def _last_sign(session: AsyncSession, started_at: datetime, started: dict | None) -> datetime:
    """The later of a run's start and the last move of any process it started."""
    ids = [uuid.UUID(i) for i in (started or {}).get("instances") or []]
    if instance := ((started or {}).get("catch_up") or {}).get("instance"):
        ids.append(uuid.UUID(instance))
    if not ids:
        return started_at
    last = await session.scalar(select(func.max(ProcHistory.at)).where(ProcHistory.instance_id.in_(ids)))
    return max(started_at, last) if last is not None else started_at


async def blocker(session: AsyncSession, owner: str, now: datetime) -> str | None:
    """What keeps the backup waiting, as the name of the first thing that is working (`BLOCKERS`) with its count and,
    for a mission run or a leased item, how long: no mission run open, no runner that is heard from working, no hand-out
    held for a session, no packet being written, no browser item leased, no code-first worker of the app on a turn and
    no work-queue handler running. None when nothing is. Work that merely waits (for the next night, for Claude's peak
    hours) is not working."""
    if (claude := await _claude_blocker(session, owner, now)) is not None:
        return claude
    runs = await _open_runs(session, owner, now)
    if runs:
        return f"mission_run_open x{len(runs)}{_hours(min(runs), now)}"
    if (writing := await session.scalar(select(func.count()).select_from(Packet).where(
            Packet.owner == owner, Packet.status == "writing"))):
        return f"packet_writing x{writing}"
    leased = (await session.scalars(select(BrowserItem.next_at).where(
        BrowserItem.owner == owner, BrowserItem.state == BrowserState.LEASED))).all()
    if leased:  # `next_at` is when the item was opened for work: just before its lease began
        return f"browser_item_leased x{len(leased)}{_hours(min(leased), now)}"
    # the app's own workers: a code-first turn of the browser, and any handler of the work queue (the minute tick that
    # asks is itself one, and is not counted)
    from app.jobsearch.browser import code as browser_code
    from app.jobsearch.work.queue import loop as queue_loop
    from app.jobsearch.work.queue import topics as queue_topics

    if turns := browser_code.turns_open():
        return f"code_turn_open x{turns}"
    if handlers := queue_loop.handlers_running(besides=(queue_topics.TICK_MINUTE,)):
        return f"queue_handler_running x{handlers}"
    return None


async def nothing_working(session: AsyncSession, owner: str, now: datetime) -> bool:
    """Whether nothing is working (`blocker` is None)."""
    return await blocker(session, owner, now) is None


async def status(session: AsyncSession, owner: str, now: datetime) -> dict:
    """What `health` shows of the backup besides its age: the day that is due and not covered (None when none is, or the
    switch is off) and what holds it (None when nothing does)."""
    s = (await profile_store.current(session, owner)).settings
    key = night_key(s, now) if s.backup_nightly else None
    if key is None or await facts.get(session, owner, FACT) == key:
        return {"due_day": None, "blocked_by": None}
    return {"due_day": key.removeprefix("day:"), "blocked_by": await blocker(session, owner, now)}


def _note_blocked(s: Settings, key: str, detail: str, now: datetime) -> None:
    """Say, at most once an hour, what a due backup waits for; a warning once it has waited over three hours."""
    global _blocked_logged_at
    if _blocked_logged_at is not None and now - _blocked_logged_at < LOG_EVERY:
        return
    _blocked_logged_at = now
    since = day_ends(s, date.fromisoformat(key.removeprefix("day:")))
    level = logging.WARNING if now - since > WARN_AFTER else logging.INFO
    log.log(level, "nightly backup: %s is due since %s; blocked by %s", key, since.isoformat(timespec="minutes"),
            detail)


async def due(owner: str, now: datetime) -> str | None:
    """The day to back up, when a backup is due now: the switch is on, the day's last ticked block has ended, the day's
    backup has not been made, and nothing is working. None otherwise (what holds it is logged, once an hour). A day that
    was missed is covered at the first quiet moment after (the owner, 2026-11-22: "after everything has stopped").
    Reads on a reader, takes no writer's turn. Inside the deadline's window (`DEADLINE`) a blocked backup holds new
    scheduled research and analysis (`holding`) and, from `FORCE_AFTER` into it, is due anyway."""
    global _hold_until
    async with db.read_session_factory()() as reader:
        s = (await profile_store.current(reader, owner)).settings
        if not s.backup_nightly or (key := night_key(s, now)) is None:
            _hold_until = None
            return None
        if await facts.get(reader, owner, FACT) == key:
            _hold_until = None
            return None
        window = deadline_window(s, key)
        detail = await blocker(reader, owner, now)
        failed = _failed_at is not None and now - _failed_at < RETRY_AFTER
        if window is None or not window[0] <= now < window[1] or failed or detail is None:
            _hold_until = None
        else:
            _hold_until = min(now + HOLD_FOR, window[1])
        if detail is None:
            return key
        if window is not None and window[0] + FORCE_AFTER <= now < window[1]:
            log.warning("nightly backup: %s is made now, past its %s deadline, while still working: %s", key,
                        DEADLINE.strftime("%H:%M"), detail)
            return key
        _note_blocked(s, key, detail, now)
        return None


def folder_and_source() -> tuple[Path, Path] | None:
    """The data folder's `backups/` and the SQLite file to back up; None without a data folder or with a database that
    is not a SQLite file (nothing to back up this way)."""
    data = app_settings.data_dir()
    url = db.engine().url  # the database this program is using, as it was started
    if data is None or url.get_backend_name() != "sqlite" or not url.database or url.database == ":memory:":
        return None
    return data / "backups", Path(url.database)


async def start_if_due(owner: str, now: datetime) -> bool:
    """The minute tick's look: start the night's backup when it is due. Never raises and never waits for the backup (it
    runs as a task of this program). True when it started one."""
    global _running, _hold_until
    if _running is not None and not _running.done():
        return False
    if _failed_at is not None and now - _failed_at < RETRY_AFTER:
        return False
    try:
        key = await due(owner, now)
        if key is None or folder_and_source() is None:
            return False
    except Exception:
        log.warning("nightly backup: the look at whether one is due failed; the next minute tries again",
                    exc_info=True)
        return False
    # `due` awaited: a second tick that began meanwhile may have started the backup (two backups a second apart, seen
    # 2026-11-22), so look again; nothing awaits between this look and the task being set
    if _running is not None and not _running.done():
        return False
    _hold_until = None  # it is going: nothing is held for it
    _running = asyncio.create_task(run(owner, key))
    return True


async def run(owner: str, key: str) -> bool:
    """The process `nightly_backup`, step by step: nothing is held between the steps, so a restart cuts it short and the
    night is still uncovered. The night is marked covered when its backup is written and checked (`write_step`), so a
    prune or a record that fails after it leaves the night covered. Never raises. True when the process ended well."""
    global _failed_at, _hold_until
    try:
        engine = process.stepped_engine()
        async with db.session_factory()() as session:
            for earlier in (await session.scalars(select(ProcInstance.id).where(
                    ProcInstance.process_key == process.NIGHTLY_BACKUP, ProcInstance.subject == _subject(owner),
                    ProcInstance.status.in_((RUNNING, WAITING))))).all():
                await stuck.cancel_instance(session, earlier, "a later backup began", "the nightly backup")
            instance = await engine.start(session, process.NIGHTLY_BACKUP, {"owner": owner, "night": key},
                                          subject=_subject(owner))
            await session.commit()
            ended = await process.run_deferred(session, engine, instance.id)
            await session.commit()
            ok = ended.status == COMPLETED
            error = ended.error
        if ok:
            _failed_at = None
            return True
        raise RuntimeError(error or "the process did not finish")
    except Exception as error:
        _failed_at = utc_now()
        _hold_until = None
        _tally(key, "backup:failed")
        log.warning("nightly backup: it was not made (%s); the next try is in an hour", error, exc_info=True)
        return False


#: At most this many earlier days are named as covered by one backup.
COVER_DAYS_MAX = 14


def _older_days(last: str | None, key: str) -> list[date]:
    """The days after the last one covered and before `key`: days whose own backup was never made (the day was dropped
    when a newer one became due, found 2026-12-05). Each backup holds all the earlier data, so the one for `key` covers
    them. Empty without a last covered day."""
    try:
        first = date.fromisoformat(str(last).removeprefix("day:")) + timedelta(days=1)
        newest = date.fromisoformat(key.removeprefix("day:"))
    except ValueError:
        return []
    days = [first + timedelta(days=n) for n in range((newest - first).days)]
    return days[-COVER_DAYS_MAX:]


def _cover(key: str, covers: list[date]) -> None:
    """Say which earlier days the backup for `key` covers, and mark each as covered in its own day's tally so nothing
    reads as due for it. Never raises."""
    if not covers:
        return
    for day in covers:
        day_tally.member(day, "backup:covered", f"day:{day.isoformat()}")
    log.info("nightly backup: %s was made; covers=%s", key, ",".join(day.isoformat() for day in covers))


def _tally(key: str | None, name: str, amount: float = 1) -> None:
    """Add to the covered day's tally (the figure `storage`, docs/PRD.md path 50.5). Never raises."""
    try:
        day_tally.add(date.fromisoformat(str(key).removeprefix("day:")), name, amount)
    except ValueError:
        return


def _subject(owner: str) -> str:
    return f"jobsearch-backup:{owner}"


# --- the steps of the process ---------------------------------------------------------------------------------------


async def write_step(session: AsyncSession, instance: ProcInstance, data: dict) -> dict:
    """Write the backup: SQLite's online backup, checked, compressed and moved into place (nothing is deleted)."""
    found = folder_and_source()
    if found is None:
        raise ActionError("no_database", "there is no SQLite database in a data folder to back up")
    folder, source = found
    # The runner's `session.get` may have opened a writer's transaction; the copy takes minutes, so let the turn and the
    # file's write lock go first (docs/PRD.md path 17.11).
    await db.release(session)
    began = _monotonic()
    try:
        made = await asyncio.to_thread(backups.files.write, source, folder, utc_now())
    except backups.files.base.Stop as stop:
        raise ActionError("not_kept", str(stop)) from None
    size = made.stat().st_size
    _tally(data.get("night"), "backup:seconds", _monotonic() - began)
    _tally(data.get("night"), "backup:writes")
    _tally(data.get("night"), "backup:bytes", size)
    await _mark_covered(data["owner"], data.get("night"))
    return {"name": made.name, "bytes": size}


async def _mark_covered(owner: str, key: str | None) -> None:
    """The night is covered once its backup is written and checked, not when the steps after it have ended: a prune or
    a record that fails later does not make the next hour's try write the whole backup again (deep review 2, item 61;
    the owner, 2026-12-07). The days between the last covered one and this are covered by it too (`_older_days`)."""
    if key is None:
        return
    async with db.session_factory()() as session:
        covers = _older_days(await facts.get(session, owner, FACT), key)
        await facts.put(session, owner, FACT, key)
        await session.commit()
    _cover(key, covers)


async def prune_step(session: AsyncSession, instance: ProcInstance, data: dict) -> dict:
    """Delete the unmarked backups older than the days kept, of every kind, never the one just made and never an
    update's (marked) one."""
    found = folder_and_source()
    if found is None:
        raise ActionError("no_database", "there is no SQLite database in a data folder to back up")
    folder, _source = found
    async with db.read_session_factory()() as reader:
        days = (await profile_store.current(reader, data["owner"])).settings.backup_days_kept
    made = folder / data["written"]["name"]
    gone = await asyncio.to_thread(backups.files.prune, folder, days, utc_now(), made)
    return {"days": days, "deleted": len(gone)}


async def record_step(session: AsyncSession, instance: ProcInstance, data: dict) -> dict:
    """Say in Activity that the backup was made, with its size."""
    written, pruned = data["written"], data["pruned"]
    older = f", {pruned['deleted']} older deleted" if pruned["deleted"] else ""
    megabytes = backups.files.base.megabytes(int(written["bytes"]))
    _tally(data.get("night"), "backup:ok")
    try:
        day = date.fromisoformat(str(data.get("night")).removeprefix("day:"))
        day_tally.member(day, "backup:covered", str(data["night"]))
        day_tally.member(day, "backup:at", iso_utc(utc_now()))
    except ValueError:
        pass
    await trail.record(session, data["owner"], event=EVENT, actor="app", who=trail.APP_WHO,
                       sentence=f"The nightly backup was made: {megabytes}, kept {pruned['days']} days{older}.")
    return {}


def _register() -> None:
    for action, fn, inputs, outputs, words in (
        ("jobs.backup_write", write_step, ["owner"], ["written"],
         "Writes the backup: SQLite's online backup of the database, checked and compressed under a temporary name and "
         "moved into the data folder's backups folder when whole. Deletes nothing."),
        ("jobs.backup_prune", prune_step, ["owner", "written"], ["pruned"],
         "Deletes the backups in the backups folder that are older than the days kept, of every kind, never the one "
         "just written."),
        ("jobs.backup_record", record_step, ["owner", "written", "pruned"], [],
         "Says in Activity that the nightly backup was made, with its size."),
    ):
        registry.register(action, fn, inputs=inputs, outputs=outputs, description=words, source=SOURCE)


_register()
