"""The nightly backup (docs/PRD.md path 17.11, `work/night_backup.py`, `playbooks/jobsearch/nightly_backup.bpmn`): a
compressed backup of the database in the data folder after the night's run, once everything has stopped, once for a
night; the owner's two settings, and the days kept pruning every kind of backup. Temporary folders and an injected
clock; everything is made up."""

import asyncio
import gzip
import logging
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from process_engine.model import SERVICE
from process_engine.models import ProcHistory, ProcInstance
from sqlalchemy import select

from app import backups, db
from app.jobsearch import facts, process
from app.jobsearch.missions import core as missions
from app.jobsearch.models import BrowserItem, MissionRun
from app.jobsearch.profile import schema
from app.jobsearch.profile import store as profile_store
from app.jobsearch.work import day_tally, night_backup
from app.models.agent import AgentRunner
from app.models.work import TrailEvent
from tests.support import OWNER, PROFILE, load_profile

#: The grids of the missions that read the network tick 1 to 7 AM (the day's ticked hours; the zone is UTC here).
WINDOW = {"run_hours": {m: schema.grid_of(range(1, 7)) for m in schema.NETWORK_MISSIONS}}
#: The made-up profile with those grids (`load_profile(session, OWNER, **WINDOW_PROFILE)`).
WINDOW_PROFILE = {"settings": {**PROFILE["settings"], **WINDOW}}
#: 08:00 UTC: the day's last ticked block (to 07:00) ended an hour ago.
MORNING = datetime(2026, 11, 22, 8, 0, tzinfo=UTC)
LAST_NIGHT = "day:2026-11-22"


@pytest.fixture
def data_folder(js, monkeypatch, tmp_path):
    """The data folder the engine backs up into, and the clock of the backup's name and its pruning fixed."""
    monkeypatch.setenv("RESUMEBOT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(night_backup, "utc_now", lambda: MORNING)
    monkeypatch.setattr(night_backup, "_running", None)
    monkeypatch.setattr(night_backup, "_failed_at", None)
    monkeypatch.setattr(night_backup, "_hold_until", None)
    return tmp_path


async def _save(**change) -> None:
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, **WINDOW_PROFILE)
        current = (await profile_store.current(session, OWNER)).settings.model_dump(mode="json")
        await profile_store.save(session, OWNER, "settings", {**current, **change}, by="test")
        await session.commit()


async def _covered() -> str | None:
    async with db.read_session_factory()() as reader:
        return await facts.get(reader, OWNER, night_backup.FACT)


def _made(folder: Path) -> list[str]:
    return sorted(p.name for p in (folder / "backups").iterdir()) if (folder / "backups").is_dir() else []


# --- the two settings -----------------------------------------------------------------------------


def test_the_switch_is_on_and_seven_days_are_kept_until_the_owner_says_otherwise_and_the_script_agrees():
    s = schema.Settings()
    assert (s.backup_nightly, s.backup_days_kept) == (True, 7)
    assert backups.files.DEFAULT_DAYS == s.backup_days_kept, "the update's backup script reads the same default"
    assert schema.Settings(backup_nightly=False).backup_nightly is False
    assert schema.Settings(backup_days_kept=5_000).backup_days_kept == 5_000, "no most"


def test_a_stored_value_that_is_none_of_that_reads_as_the_default_and_never_fails_the_load():
    for bad in (0, -3, "many", None, True, 2.5):
        assert schema.Settings(backup_days_kept=bad).backup_days_kept == 7
    for bad in ("yes", 1, None):
        assert schema.Settings(backup_nightly=bad).backup_nightly is True
    assert schema.parse("settings", {}).backup_days_kept == 7, "a version saved without them reads the defaults"


# --- which night, and when nothing is working -----------------------------------------------------------------------


def test_the_day_to_cover_is_the_one_whose_last_ticked_block_ended_most_recently():
    s = schema.Settings(**WINDOW)
    assert night_backup.night_key(s, MORNING) == LAST_NIGHT
    assert night_backup.night_key(s, MORNING.replace(hour=23)) == LAST_NIGHT
    # inside the block the day that has ended is the one before
    assert night_backup.night_key(s, MORNING.replace(hour=3)) == "day:2026-11-21"
    # a block that runs on to midnight ends with the day, even at midnight (the owner, 2026-11-28)
    every_hour = schema.Settings(run_hours={m: schema.grid_of(range(24)) for m in schema.RUN_MISSIONS})
    assert night_backup.night_key(every_hour, MORNING) == "day:2026-11-21"
    assert night_backup.night_key(every_hour, MORNING.replace(day=23, hour=0, minute=0)) == LAST_NIGHT
    # a day with no ticked hour is done at its own end
    nothing = schema.Settings(run_hours={m: schema.grid_of([]) for m in schema.RUN_MISSIONS})
    assert night_backup.night_key(nothing, MORNING) == "day:2026-11-21"


async def test_something_working_means_a_run_open_a_runner_busy_a_hand_out_held_or_a_packet_written(js):
    async def idle() -> bool:
        async with db.read_session_factory()() as reader:
            return await night_backup.nothing_working(reader, OWNER, MORNING)

    async with db.session_factory()() as session:
        await load_profile(session, OWNER, **WINDOW_PROFILE)
        await session.commit()
    assert await idle() is True
    async with db.session_factory()() as session:
        run = await missions.open_run(session, OWNER, missions.READ, started_by="test", summary="", started={},
                                      at=MORNING)
        await session.commit()
    assert await idle() is False
    async with db.session_factory()() as session:
        (await session.get(MissionRun, run.id)).outcome = "done"
        await session.commit()
    assert await idle() is True
    async with db.session_factory()() as session:
        session.add(AgentRunner(owner=OWNER, name="session-1", state="working", kind="scout", since=MORNING,
                                seen_at=MORNING))
        await session.commit()
    assert await idle() is False
    async with db.session_factory()() as session:  # a runner that has said nothing for a long time is not working
        for row in (await session.scalars(select(AgentRunner))).all():
            row.seen_at = MORNING - timedelta(days=1)
        await session.commit()
    assert await idle() is True


# --- the process ----------------------------------------------------------------------------------


def test_the_file_is_the_order_write_then_prune_then_say_so():
    library = process.build_library().get(process.NIGHTLY_BACKUP)
    assert [(e.id, e.action) for e in library.elements.values() if e.kind == SERVICE] == [
        ("Write_backup", "jobs.backup_write"), ("Prune_old", "jobs.backup_prune"),
        ("Record_backup", "jobs.backup_record")]


async def test_a_run_writes_a_compressed_backup_prunes_by_the_days_kept_says_so_and_marks_the_night(data_folder):
    old = data_folder / "backups"
    old.mkdir()
    names = ["resumebot-20261101-000000Z.sqlite3.gz", "resumebot-20261101-000000Z.sqlite3",
             "resumebot-20261101-000000Z.dump", "resumebot-20261120-000000Z.sqlite3.gz"]
    for name in names:
        (old / name).write_bytes(b"x")
    assert await night_backup.run(OWNER, LAST_NIGHT) is True
    assert _made(data_folder) == ["resumebot-20261120-000000Z.sqlite3.gz", "resumebot-20261122-080000Z.sqlite3.gz"]
    with gzip.open(data_folder / "backups" / "resumebot-20261122-080000Z.sqlite3.gz") as reading:
        assert reading.read(15) == b"SQLite format 3"
    assert await _covered() == LAST_NIGHT
    async with db.read_session_factory()() as reader:
        line = (await reader.scalars(select(TrailEvent).where(TrailEvent.event == night_backup.EVENT))).one()
    assert "MB" in line.sentence and "7 days" in line.sentence and "3 older deleted" in line.sentence


async def test_the_write_step_copies_with_the_writers_turn_let_go(data_folder, monkeypatch):
    """Called inside a writer's transaction (the process runner's `session.get` can open one), the step lets it go
    before the copy, which takes minutes on a large file, and the turn is free during it (docs/PRD.md path 17.11)."""
    free: list[bool] = []
    key = f"\0turn:{db.engine().url.database}"

    def copy(src, folder, now):
        free.append(not db._named[key][1].locked())  # the file's one writer's turn, as test_db_two_programs reads it
        return backups.files.write_real(src, folder, now)

    monkeypatch.setattr(backups.files, "write_real", backups.files.write, raising=False)
    monkeypatch.setattr(backups.files, "write", copy)
    async with db.session_factory()() as session:
        await session.execute(select(ProcInstance.id).limit(1))  # begins the writer's transaction, taking the turn
        assert db._named[key][1].locked()
        await night_backup.write_step(session, None, {"owner": OWNER, "night": LAST_NIGHT})  # type: ignore[arg-type]
    assert free == [True]


async def test_the_backup_restores_to_the_database_it_was_made_from(data_folder):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, **WINDOW_PROFILE)
        await session.commit()
    assert await night_backup.run(OWNER, LAST_NIGHT) is True
    (made,) = (data_folder / "backups").iterdir()
    unpacked = data_folder / "restored.db"
    backups.files.unpack(made, unpacked)
    assert backups.files.base.check_sqlite_file(unpacked) is None
    conn = sqlite3.connect(unpacked)
    try:
        assert conn.execute("SELECT count(*) FROM profile_versions").fetchone()[0] > 0
    finally:
        conn.close()


async def test_a_changed_days_kept_reaches_the_next_backup(data_folder):
    folder = data_folder / "backups"
    folder.mkdir()
    for days_ago in (1, 3, 6):
        (folder / backups.files.stamp_name("sqlite3.gz", MORNING - timedelta(days=days_ago))).write_bytes(b"x")
    await _save(backup_days_kept=2)
    await night_backup.run(OWNER, LAST_NIGHT)
    assert _made(data_folder) == ["resumebot-20261121-080000Z.sqlite3.gz", "resumebot-20261122-080000Z.sqlite3.gz"]


async def test_a_backup_that_fails_its_check_keeps_nothing_deletes_nothing_and_leaves_the_night_open(
        data_folder, monkeypatch):
    folder = data_folder / "backups"
    folder.mkdir()
    (folder / "resumebot-20260101-000000Z.sqlite3.gz").write_bytes(b"x")
    monkeypatch.setattr(backups.files.base, "check_sqlite_file", lambda path: "quick_check: broken")
    assert await night_backup.run(OWNER, LAST_NIGHT) is False
    assert _made(data_folder) == ["resumebot-20260101-000000Z.sqlite3.gz"]
    assert await _covered() is None
    assert night_backup._failed_at == MORNING


# --- when it starts -------------------------------------------------------------------------------


async def _finished() -> None:
    task = night_backup._running
    assert task is not None
    await task


async def test_the_tick_starts_one_backup_when_the_night_has_ended_and_nothing_works_and_only_one_a_night(
        data_folder):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, **WINDOW_PROFILE)
        await session.commit()
    assert await night_backup.start_if_due(OWNER, MORNING) is True
    assert await night_backup.start_if_due(OWNER, MORNING) is False, "one is going"
    await _finished()
    assert len(_made(data_folder)) == 1 and await _covered() == LAST_NIGHT
    assert await night_backup.start_if_due(OWNER, MORNING + timedelta(minutes=1)) is False, "the night is covered"
    assert await night_backup.start_if_due(OWNER, MORNING + timedelta(hours=14)) is False, "still the same night"
    assert await night_backup.start_if_due(OWNER, MORNING + timedelta(hours=24)) is True, "the next night's"
    await _finished()


async def test_two_ticks_at_once_start_one_backup_not_two(data_folder):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, **WINDOW_PROFILE)
        await session.commit()
    started = await asyncio.gather(night_backup.start_if_due(OWNER, MORNING), night_backup.start_if_due(OWNER, MORNING))
    assert sorted(started) == [False, True]
    await _finished()
    assert len(_made(data_folder)) == 1


async def test_the_nightly_prune_leaves_the_update_backup_and_the_update_one_is_not_counted_as_a_night(data_folder):
    old = data_folder / "backups"
    old.mkdir()
    (old / "resumebot-20261101-000000Z-update.sqlite3.gz").write_bytes(b"x")
    assert await night_backup.run(OWNER, LAST_NIGHT) is True
    assert _made(data_folder) == [
        "resumebot-20261101-000000Z-update.sqlite3.gz", "resumebot-20261122-080000Z.sqlite3.gz"]


async def test_the_tick_waits_while_anything_is_working_and_starts_at_the_first_quiet_moment(data_folder):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, **WINDOW_PROFILE)
        run = await missions.open_run(session, OWNER, missions.READ, started_by="test", summary="", started={},
                                      at=MORNING)
        await session.commit()
    assert await night_backup.start_if_due(OWNER, MORNING) is False
    assert await night_backup.start_if_due(OWNER, MORNING + timedelta(hours=3)) is False, "the night's work ran long"
    assert _made(data_folder) == []
    async with db.session_factory()() as session:
        (await session.get(MissionRun, run.id)).outcome = "done"
        await session.commit()
    assert await night_backup.start_if_due(OWNER, MORNING + timedelta(hours=3, minutes=1)) is True
    await _finished()
    assert len(_made(data_folder)) == 1


async def test_the_tick_starts_nothing_inside_a_block_when_the_day_before_is_covered(data_folder):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, **WINDOW_PROFILE)
        await facts.put(session, OWNER, night_backup.FACT, "day:2026-11-21")
        await session.commit()
    inside = MORNING.replace(hour=3)
    assert await night_backup.start_if_due(OWNER, inside) is False, "yesterday is covered; today's block is on"


async def test_with_the_switch_off_no_nightly_backup_is_made(data_folder):
    await _save(backup_nightly=False)
    assert await night_backup.start_if_due(OWNER, MORNING) is False
    assert _made(data_folder) == []
    await _save(backup_nightly=True)  # a change reaches the next look
    assert await night_backup.start_if_due(OWNER, MORNING) is True
    await _finished()


async def test_a_failed_backup_is_tried_again_an_hour_later_and_not_before(data_folder, monkeypatch):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, **WINDOW_PROFILE)
        await session.commit()
    real = backups.files.base.check_sqlite_file
    monkeypatch.setattr(backups.files.base, "check_sqlite_file", lambda path: "quick_check: broken")
    assert await night_backup.start_if_due(OWNER, MORNING) is True
    await _finished()
    assert await night_backup.start_if_due(OWNER, MORNING + timedelta(minutes=30)) is False
    monkeypatch.setattr(backups.files.base, "check_sqlite_file", real)
    assert await night_backup.start_if_due(OWNER, MORNING + timedelta(hours=1, minutes=1)) is True
    await _finished()
    assert len(_made(data_folder)) == 1


async def test_without_a_data_folder_nothing_is_started(js, monkeypatch):
    monkeypatch.delenv("RESUMEBOT_DATA_DIR", raising=False)
    monkeypatch.setattr(night_backup, "_running", None)
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, **WINDOW_PROFILE)
        await session.commit()
    assert await night_backup.start_if_due(OWNER, MORNING) is False


# --- nothing leaves the computer ------------------------------------------------------------------


def test_no_code_reads_a_second_place_for_backups():
    root = Path(__file__).resolve().parents[4]
    code = [*(root / "app" / "backend" / "app").rglob("*.py"), *(root / "scripts").glob("*.py"),
            *(root / "scripts" / "lib").glob("*.py"), *(root / "app" / "scripts").rglob("*.py")]
    words = ("RESUMEBOT_BACKUP_DIR", "second_place", "copy_to(")
    named = [p.name for p in code
             if not p.name.startswith("test_") and any(word in p.read_text(encoding="utf-8") for word in words)]
    assert named == []


async def test_a_day_is_due_after_its_last_block_and_a_missed_day_at_the_first_quiet_moment(data_folder):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, **WINDOW_PROFILE)
        await facts.put(session, OWNER, night_backup.FACT, "day:2026-11-21")
        await session.commit()
    inside = MORNING.replace(hour=3)
    assert await night_backup.due(OWNER, inside) is None, "today's last block (to 07:00) has not ended"
    assert await night_backup.start_if_due(OWNER, inside) is False
    assert _made(data_folder) == []
    assert await night_backup.due(OWNER, MORNING) == LAST_NIGHT, "after the block the day is covered"
    async with db.session_factory()() as session:  # yesterday's was missed: it is covered even inside today's block
        await facts.put(session, OWNER, night_backup.FACT, "day:2026-11-20")
        await session.commit()
    assert await night_backup.due(OWNER, inside) == "day:2026-11-21", "a day whose last block ended is not waited on"


async def test_after_the_window_a_code_worker_on_a_turn_or_a_queue_handler_running_holds_the_backup_back(
        data_folder, monkeypatch):
    from app.jobsearch.browser import code as browser_code
    from app.jobsearch.work.queue import loop as queue_loop

    async with db.session_factory()() as session:
        await load_profile(session, OWNER, **WINDOW_PROFILE)
        await session.commit()
    monkeypatch.setattr(browser_code, "_turns_open", 1)
    assert await night_backup.due(OWNER, MORNING) is None, "a code-first worker is on a turn"
    monkeypatch.setattr(browser_code, "_turns_open", 0)
    dispatcher = queue_loop.Dispatcher(OWNER)
    dispatcher.in_flight["posting.sift"] = object()  # type: ignore[assignment]
    monkeypatch.setattr(queue_loop, "_running", [dispatcher])
    assert await night_backup.due(OWNER, MORNING) is None, "a handler of the queue is running"
    dispatcher.in_flight.clear()
    dispatcher.in_flight["tick.minute"] = object()  # type: ignore[assignment]
    assert await night_backup.due(OWNER, MORNING) == LAST_NIGHT, "the minute tick that asks is not counted"
    assert await night_backup.start_if_due(OWNER, MORNING) is True
    await _finished()
    assert len(_made(data_folder)) == 1


# --- what a due backup waits for is named (PRD 17.11) -----------------------------------------------------------


async def _lease_item(at: datetime) -> None:
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, **WINDOW_PROFILE)
        session.add(BrowserItem(id=uuid.uuid4(), owner=OWNER, kind="listing", target="t", link="https://x.test/a",
                                domain="x.test", state="leased", tries=0, next_at=at, priority=1, order_at=at,
                                code_only=False, created_at=at, leased_by="w", lease_until=MORNING))
        await session.commit()


async def test_a_due_day_blocked_by_a_leased_item_says_so_once_an_hour(data_folder, monkeypatch, caplog):
    monkeypatch.setattr(night_backup, "_blocked_logged_at", None)
    await _lease_item(MORNING - timedelta(hours=6))
    with caplog.at_level(logging.INFO, logger=night_backup.log.name):
        assert await night_backup.due(OWNER, MORNING) is None
        assert await night_backup.due(OWNER, MORNING + timedelta(minutes=30)) is None
        first = [r for r in caplog.records if "browser_item_leased" in r.getMessage()]
        assert len(first) == 1 and "x1 for 6.0 h" in first[0].getMessage() and first[0].levelno == logging.INFO
        assert await night_backup.due(OWNER, MORNING + timedelta(hours=1)) is None
    assert len([r for r in caplog.records if "browser_item_leased" in r.getMessage()]) == 2


async def test_a_block_over_three_hours_past_the_day_end_is_a_warning(data_folder, monkeypatch, caplog):
    monkeypatch.setattr(night_backup, "_blocked_logged_at", None)
    await _lease_item(MORNING)
    with caplog.at_level(logging.INFO, logger=night_backup.log.name):
        await night_backup.due(OWNER, MORNING + timedelta(hours=4))
    assert [r.levelno for r in caplog.records if "blocked by" in r.getMessage()] == [logging.WARNING]


async def test_a_working_queue_handler_is_named(data_folder, monkeypatch):
    from app.jobsearch.work.queue import loop as queue_loop

    monkeypatch.setattr(night_backup, "_blocked_logged_at", None)
    monkeypatch.setattr(queue_loop, "handlers_running", lambda besides=(): 2)
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, **WINDOW_PROFILE)
        await session.commit()
    async with db.read_session_factory()() as reader:
        assert await night_backup.blocker(reader, OWNER, MORNING) == "queue_handler_running x2"
        assert await night_backup.claude_idle(reader, OWNER, MORNING) is True


async def test_health_names_the_blocker_while_blocked_and_none_when_clear(data_folder):
    from app.jobsearch.owner_actions import runner

    await _lease_item(MORNING - timedelta(hours=2))

    async def backup() -> dict:
        async with db.session_factory()() as session:
            return (await runner.read(session, OWNER, "health", {}))["result"]["backup"]

    blocked = await backup()
    assert blocked["due_day"] is not None and blocked["blocked_by"].startswith("browser_item_leased")
    async with db.session_factory()() as session:
        for row in (await session.scalars(select(BrowserItem))).all():
            row.state = "done"
        await session.commit()
    clear = await backup()
    assert clear["blocked_by"] is None and "age_hours" in clear


# --- what the day's tally keeps for the figure `storage` (docs/PRD.md path 50.5) ------------------------------------


async def test_a_backup_records_its_seconds_bytes_and_the_day_it_covers(data_folder, monkeypatch):
    day_tally.reset()
    ticks = iter([100.0, 190.0])
    monkeypatch.setattr(night_backup, "_monotonic", lambda: next(ticks))
    assert await night_backup.run(OWNER, LAST_NIGHT) is True
    async with db.read_session_factory()() as reader:
        tally = await day_tally.read(reader, OWNER, datetime(2026, 11, 22).date())
    assert tally["sums"]["backup:seconds"] == 90 and tally["sums"]["backup:ok"] == 1
    assert tally["sums"]["backup:bytes"] == (data_folder / "backups" / _made(data_folder)[0]).stat().st_size
    assert LAST_NIGHT in tally["sets"]["backup:covered"] and "backup:failed" not in tally["sums"]


async def test_a_failed_backup_counts_as_a_failed_attempt_and_covers_nothing(data_folder, monkeypatch):
    day_tally.reset()
    monkeypatch.setattr(backups.files.base, "check_sqlite_file", lambda path: "quick_check: broken")
    assert await night_backup.run(OWNER, LAST_NIGHT) is False
    async with db.read_session_factory()() as reader:
        tally = await day_tally.read(reader, OWNER, datetime(2026, 11, 22).date())
    assert tally["sums"]["backup:failed"] == 1 and "backup:ok" not in tally["sums"]
    assert "backup:covered" not in tally["sets"]


# --- a run that has done nothing for hours is not work in progress --------------------------------------------------


async def _import_run(started: datetime, instance_moved: datetime | None = None) -> None:
    """An open catch-up after an import, opened at `started`, whose process last moved at `instance_moved`."""
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, **WINDOW_PROFILE)
        instance = ProcInstance(process_key=process.CATCH_UP, file_hash="x", status="waiting", data={"owner": OWNER})
        session.add(instance)
        await session.flush()
        if instance_moved is not None:
            session.add(ProcHistory(instance_id=instance.id, seq=1, kind="move", at=instance_moved))
        await missions.open_run(session, OWNER, missions.ANALYSE, started_by="import", summary="", at=started,
                                started={"catch_up": {"instance": str(instance.id)}, "instances": [str(instance.id)]})
        await session.commit()


async def _idle() -> bool:
    async with db.read_session_factory()() as reader:
        return await night_backup.nothing_working(reader, OWNER, MORNING)


async def test_a_catch_up_run_with_no_sign_for_hours_does_not_hold_the_backup(data_folder):
    await _import_run(MORNING - timedelta(hours=22))
    assert await _idle() is True
    assert await night_backup.start_if_due(OWNER, MORNING) is True, "the backup is due and only a stale run is open"
    await _finished()
    assert len(_made(data_folder)) == 1


async def test_a_catch_up_run_whose_process_moved_lately_still_holds_the_backup(data_folder):
    await _import_run(MORNING - timedelta(hours=22), instance_moved=MORNING - timedelta(minutes=10))
    assert await _idle() is False
    assert "mission_run_open" in (await _blocker() or "")


async def test_a_run_that_started_lately_holds_the_backup_whoever_started_it(data_folder):
    await _import_run(MORNING - timedelta(minutes=10))
    assert await _idle() is False


async def test_a_scheduled_run_open_for_hours_still_holds_the_backup(data_folder):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, **WINDOW_PROFILE)
        await missions.open_run(session, OWNER, missions.READ, started_by="schedule", summary="", started={},
                                at=MORNING - timedelta(hours=5))
        await session.commit()
    assert await _idle() is False


async def _blocker() -> str | None:
    async with db.read_session_factory()() as reader:
        return await night_backup.blocker(reader, OWNER, MORNING)


async def test_a_backup_for_a_newer_day_covers_the_older_days_it_missed_and_says_so(data_folder, caplog):
    day_tally.reset()
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, **WINDOW_PROFILE)
        await facts.put(session, OWNER, night_backup.FACT, "day:2026-11-19")
        await session.commit()
    now = MORNING  # 11-20 and 11-21 were never backed up, 11-22 is due
    key = "day:2026-11-22"
    assert await night_backup.due(OWNER, now) == key
    with caplog.at_level(logging.INFO, logger=night_backup.__name__):
        assert await night_backup.run(OWNER, key) is True
    assert len(_made(data_folder)) == 1, "one backup, not one for each day"
    assert any("covers=2026-11-20,2026-11-21" in r.getMessage() for r in caplog.records)
    assert await _covered() == key
    assert await night_backup.due(OWNER, now) is None
    async with db.read_session_factory()() as reader:
        assert (await night_backup.status(reader, OWNER, now))["due_day"] is None
        for day in ("2026-11-20", "2026-11-21", "2026-11-22"):
            tally = await day_tally.read(reader, OWNER, datetime.fromisoformat(day).date())
            assert f"day:{day}" in tally["sets"]["backup:covered"], day


# --- the deadline: "backup by 23:30" (the owner, 2026-12-05; docs/PRD.md 17.11) -------------------------------

EVENING = datetime(2026, 11, 22, 23, 0, tzinfo=UTC)


async def _a_run_is_open() -> None:
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, **WINDOW_PROFILE)
        await missions.open_run(session, OWNER, missions.READ, started_by="test", summary="", started={}, at=MORNING)
        await session.commit()


async def _held_at(now: datetime) -> bool:
    return night_backup.holding(now)


async def test_before_the_deadline_a_blocked_backup_is_not_due_and_nothing_is_held(data_folder):
    await _a_run_is_open()
    assert await night_backup.due(OWNER, EVENING + timedelta(minutes=29)) is None
    assert await _held_at(EVENING + timedelta(minutes=29)) is False


async def test_after_the_deadline_a_blocked_backup_holds_new_research_and_analysis_but_not_the_mail(data_folder):
    from app.jobsearch.work import schedule_gate

    await _a_run_is_open()
    every_hour = schema.Settings(run_hours={m: schema.grid_of(range(24)) for m in schema.RUN_MISSIONS})
    now = EVENING + timedelta(minutes=31)
    assert await night_backup.due(OWNER, now) is None, "not forced until 15 minutes in"
    assert night_backup.holding(now) is True
    async with db.read_session_factory()() as reader:
        assert await schedule_gate.running(reader, OWNER, every_hour, "research_employers", now) is False
        assert await schedule_gate.running(reader, OWNER, every_hour, "analyse_finds", now) is False
        assert await schedule_gate.running(reader, OWNER, every_hour, "read_mail", now) is True
    assert schedule_gate.rung_open(every_hour, "employer_research", now) is False
    assert schedule_gate.rung_open(every_hour, "analysis", now) is False
    assert schedule_gate.rung_open(every_hour, "mail", now) is True
    assert schedule_gate.step_open(every_hour, "employer", now) is False
    assert schedule_gate.step_open(every_hour, "search", now) is True, "the scout is not held"


async def test_fifteen_minutes_into_the_deadline_a_blocked_backup_is_made_anyway_and_the_log_names_what_worked(
        data_folder, caplog):
    await _a_run_is_open()
    with caplog.at_level(logging.WARNING):
        assert await night_backup.due(OWNER, EVENING + timedelta(minutes=46)) == LAST_NIGHT
    assert "mission_run_open" in caplog.text and "deadline" in caplog.text
    assert await night_backup.due(OWNER, EVENING + timedelta(minutes=44)) is None


async def test_a_forced_backup_is_never_a_second_one_and_a_failure_waits_an_hour(data_folder, monkeypatch):
    await _a_run_is_open()
    forced = EVENING + timedelta(minutes=46)
    assert await night_backup.start_if_due(OWNER, forced) is True
    assert night_backup.holding(forced) is False, "going: nothing is held for it"
    assert await night_backup.start_if_due(OWNER, forced + timedelta(minutes=1)) is False
    await _finished()
    monkeypatch.setattr(night_backup, "_failed_at", forced)
    assert await night_backup.start_if_due(OWNER, forced + timedelta(minutes=10)) is False, "RETRY_AFTER"


async def test_a_covered_day_holds_nothing(data_folder):
    await _a_run_is_open()
    async with db.session_factory()() as session:
        await facts.put(session, OWNER, night_backup.FACT, LAST_NIGHT)
        await session.commit()
    now = EVENING + timedelta(minutes=31)
    assert await night_backup.due(OWNER, now) is None
    assert night_backup.holding(now) is False


async def test_the_hold_lifts_when_the_backup_is_made_and_is_gone_by_half_past_midnight(data_folder, monkeypatch):
    await _a_run_is_open()
    now = EVENING + timedelta(minutes=31)
    await night_backup.due(OWNER, now)
    assert night_backup.holding(now) is True
    assert night_backup.holding(now + timedelta(minutes=58)) is True
    assert night_backup.holding(now + timedelta(minutes=59)) is False, "never past 00:30"
    await night_backup.due(OWNER, now)
    monkeypatch.setattr(night_backup, "_failed_at", now)
    await night_backup.due(OWNER, now + timedelta(minutes=1))
    assert night_backup.holding(now + timedelta(minutes=1)) is False, "a failed backup holds nothing"
    monkeypatch.setattr(night_backup, "_failed_at", None)
    assert await night_backup.due(OWNER, EVENING + timedelta(minutes=91)) is None
    assert night_backup.holding(EVENING + timedelta(minutes=91)) is False


async def test_a_last_block_that_runs_to_midnight_gets_no_hold_and_no_force(data_folder):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, **WINDOW_PROFILE)
        await missions.open_run(session, OWNER, missions.READ, started_by="test", summary="", started={}, at=MORNING)
        await session.commit()
    await _save(run_hours={m: schema.grid_of(range(18, 24)) for m in schema.RUN_MISSIONS})
    for minutes in (31, 46):
        now = EVENING + timedelta(minutes=minutes)
        assert await night_backup.due(OWNER, now) is None
        assert night_backup.holding(now) is False


async def test_with_the_switch_off_nothing_is_held_or_forced(data_folder):
    await _a_run_is_open()
    await _save(backup_nightly=False)
    now = EVENING + timedelta(minutes=46)
    assert await night_backup.due(OWNER, now) is None
    assert night_backup.holding(now) is False
