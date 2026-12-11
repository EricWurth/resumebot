"""Deep review 2, the missions lane (app 2.58.1; docs/PRD.md 25.14, 25.10, 17.11, 28.17): a failed scheduled read goes
on with what it finished, research's employers a night are the day's, the look for job systems keeps to the Research
grid, a run is cut when its block is gone from the live grid, an empty scout day starts no session, the measures count
only ticked hours and a block over midnight for both days, a resumed read is not started past its end or while search
is paused, the backup is marked covered once it is written and checked, the pre-night check is made once a night
even when it cannot say so, and the backup's hold covers the catch-up's hand-out. Made-up data, an injected clock."""

import uuid
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from app import backups, db
from app.jobsearch import facts, stages
from app.jobsearch.missions import boards_night, catch_up, measures, record
from app.jobsearch.missions import core as missions
from app.jobsearch.missions.kinds import read_boards, scout
from app.jobsearch.models import MissionRun
from app.jobsearch.postings import read_progress
from app.jobsearch.profile import schema
from app.jobsearch.work import availability, day_tally, night_backup, pre_night, schedule_gate
from app.settings import settings
from tests.builders import mission_of
from tests.employer_builders import make_employer, make_role
from tests.support import OWNER, load_profile, pin_clock, save_settings


@pytest.fixture(autouse=True)
def owner_in_utc(monkeypatch):
    monkeypatch.setattr(settings, "timezone", "UTC")


def _at(hour: int, minute: int = 0, day: int = 20) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=UTC)


# --- item 24: a failed scheduled read goes on with what it finished ----------------------------------------------


async def _failed_read(session, at: datetime, **started) -> MissionRun:
    entry = await missions.open_run(session, OWNER, missions.READ, started_by="schedule", summary="", started=started,
                                    at=at)
    record.end(entry, "failed", "It failed.", at=at + timedelta(hours=1))
    await session.flush()
    return entry


async def test_a_failed_read_restart_skips_the_boards_already_done(js, monkeypatch):
    kind = read_boards.KIND
    async with db.session_factory()() as session:
        await _failed_read(session, _at(1, 30), sites_done=["a", "b"], details_done=12, details_total=100)
        mission = await mission_of(session, OWNER, missions.READ)
        monkeypatch.setattr(read_boards, "utc_now", lambda: _at(3, 5))
        start = await kind.start(session, OWNER, mission, "schedule")
        assert start.state["sites_done"] == ["a", "b"], "the same day: the restart keeps the boards it finished"
        assert start.state["details_done"] == 12 and start.state["carry_failed"] is True
        assert "carry_from" not in start.state, "the careers pages and feed searches it may not have made are made"
        now = await missions.open_run(session, OWNER, missions.READ, started_by="schedule", summary="",
                                      started={**start.state}, at=_at(3, 5))
        await session.commit()
        entry_id = now.id
    token = read_progress.READ_RUN.set(entry_id)
    try:
        assert await boards_night._run_holds_progress(False), "its run's sites are kept, not reset"
        assert await read_progress.sites_done() == {"a", "b"}
        assert not await read_progress.carried()
    finally:
        read_progress.READ_RUN.reset(token)


async def test_a_failed_read_of_an_earlier_day_is_not_carried(js, monkeypatch):
    async with db.session_factory()() as session:
        await _failed_read(session, _at(1, 30, day=19), sites_done=["a"])
        mission = await mission_of(session, OWNER, missions.READ)
        monkeypatch.setattr(read_boards, "utc_now", lambda: _at(3, 5))
        start = await read_boards.KIND.start(session, OWNER, mission, "schedule")
        assert "carry_from" not in start.state


# --- item 25: the day's sent employers count against the research target -----------------------------------------


async def test_two_cut_reads_send_at_most_the_target(js, monkeypatch):
    pin_clock(monkeypatch, _at(9, 0), "UTC")
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await missions.ensure(session, OWNER)
        for name in ("Acme", "Beta", "Cobalt"):
            employer = await make_employer(session, name)
            session.add(make_role(employer, "Lead " + name, stages.SECOND_IMPRESSION))
        mission = await mission_of(session, OWNER, missions.RESEARCH)
        await missions.change(session, mission, by="Tester", values={"target": 2})
        await session.commit()
    async with db.session_factory()() as session:
        mission = await mission_of(session, OWNER, missions.RESEARCH)
        first = await missions.start(session, OWNER, mission, by="schedule")
        assert first is not None and len(first.started["employers"]) == 2
        first.outcome = "done"  # the first read's research ended, its employers still waiting for their reports
        await session.commit()
    async with db.session_factory()() as session:
        mission = await mission_of(session, OWNER, missions.RESEARCH)
        second = await missions.start(session, OWNER, mission, by="schedule")
        sent = second.started.get("employers") if second is not None else []
        assert not sent, "the day's two are sent: the next block's read sends no more"


# --- item 26: the look for job systems keeps to the Research employers grid --------------------------------------


async def test_look_for_boards_waits_outside_the_grid(js, monkeypatch):
    pin_clock(monkeypatch, _at(9, 0), "UTC")
    await save_settings(OWNER, run_hours={"research_employers": schema.grid_of([2, 3])})
    asked: list[int] = []

    async def running(session, owner):
        asked.append(1)
        return []

    monkeypatch.setattr(catch_up, "running", running)
    async with db.session_factory()() as session:
        assert await catch_up.look_for_boards(session, OWNER) == []
    assert asked == [], "it is not a ticked hour of Research employers: no run is looked at"


async def test_look_for_boards_runs_inside_the_grid_and_waits_while_search_is_paused(js, monkeypatch):
    pin_clock(monkeypatch, _at(9, 0), "UTC")
    await save_settings(OWNER, run_hours={"research_employers": schema.grid_of([8, 9, 10])})
    asked: list[int] = []

    async def running(session, owner):
        asked.append(1)
        return []

    monkeypatch.setattr(catch_up, "running", running)
    async with db.session_factory()() as session:
        await catch_up.look_for_boards(session, OWNER)
        assert asked == [1], "a ticked hour: it looks"
        await schedule_gate.pause(session, OWNER)
        await session.commit()
    async with db.session_factory()() as session:
        await catch_up.look_for_boards(session, OWNER)
    assert asked == [1], "search activity is paused: it does not"


# --- item 27: a run is cut when the live grid no longer ticks its hours ------------------------------------------


async def test_a_scheduled_run_is_cut_once_its_start_hour_and_now_are_unticked_on_the_live_grid(js, monkeypatch):
    now = _at(4, 0)
    pin_clock(monkeypatch, now, "UTC")
    await save_settings(OWNER, run_hours={"read_boards": schema.grid_of([9])})  # the owner unticked 1 to 7 mid-run
    async with db.session_factory()() as session:
        mission = await mission_of(session, OWNER, missions.READ)
        entry = await missions.open_run(session, OWNER, missions.READ, started_by="schedule", summary="", started={},
                                        at=_at(1, 30))
        assert await missions._block_over(session, OWNER, mission, entry, now) is True
        assert await missions._block_over(session, OWNER, mission, entry, _at(9, 20)) is False, (
            "a ticked hour now: it is not cut")


# --- item 76: a scheduled scout day with nothing waiting starts no session ---------------------------------------


async def test_an_empty_scout_day_starts_no_session(js, monkeypatch):
    searches: list[int] = []

    async def search(session, owner, focus, by):
        searches.append(1)
        return SimpleNamespace(id=uuid.uuid4(), instance_id=uuid.uuid4())

    async def no_sites(session, owner, *, scheduled=False):
        return []

    monkeypatch.setattr(scout, "_search", search)
    monkeypatch.setattr(scout, "start_sites", no_sites)
    async with db.session_factory()() as session:
        mission = await mission_of(session, OWNER, missions.SCOUT)
        start = await scout.KIND.start(session, OWNER, mission, "schedule")
        owner_asked = await scout.KIND.start(session, OWNER, mission, "you")
    assert start.outcome == "skipped" and searches == [1], "the schedule starts none; the owner's own ask still does"
    assert owner_asked.outcome == "running"


async def test_an_empty_scout_day_starts_no_pool_search(js, monkeypatch):
    """Item 76: the pool's own start (`scout.start_search(by="pool")`) is gated like the schedule's."""
    searches: list[int] = []

    async def search(session, owner, focus, by):
        searches.append(1)
        return SimpleNamespace(id=uuid.uuid4(), instance_id=uuid.uuid4())

    monkeypatch.setattr(scout, "_search", search)
    async with db.session_factory()() as session:
        await mission_of(session, OWNER, missions.SCOUT)
        with pytest.raises(scout.run.RunError):
            await scout.start_search(session, OWNER, by="pool")
        await scout.start_search(session, OWNER, by="you")
    assert searches == [1], "the pool starts none with nothing waiting; the owner's own ask still does"


# --- items 68 and 69: the measures -------------------------------------------------------------------------------

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)  # a Wednesday, noon
DAY = date(2026, 12, 2)


@pytest.fixture
def fresh_tally(js, monkeypatch):
    pin_clock(monkeypatch, NOW, "UTC")
    day_tally.reset()
    record.forget_skips()
    yield
    day_tally.reset()
    record.forget_skips()


async def test_held_hours_exclude_unticked_hours(fresh_tally):
    await save_settings(OWNER, run_hours={"read_mail": {"wed": [8, 9]}})
    for hour in (7, 8, 9, 10):  # the peak hours held it in 7 to 10; the owner ticked only 8 and 9
        record.skip("read_mail", "peak_hours", now=float(hour), when=NOW.replace(hour=hour))
    async with db.session_factory()() as session:
        figures = await measures.today(session, OWNER, NOW)
    assert figures["read_mail"]["held"] == {"peak_hours": 2}


async def test_a_midnight_crossing_run_counts_for_both_days(fresh_tally):
    await save_settings(OWNER, run_hours={"read_boards": {"tue": [22, 23], "wed": [0, 1, 2]}})
    async with db.session_factory()() as session:
        entry = await missions.open_run(session, OWNER, missions.READ, started_by="schedule", summary="", started={},
                                        at=datetime(2026, 12, 1, 22, 30, tzinfo=UTC))
        entry.outcome, entry.ended_at = "done", datetime(2026, 12, 2, 2, 30, tzinfo=UTC)
        await session.commit()
        figures = await measures.today(session, OWNER, NOW)
    got = figures["read_boards"]
    assert (got["ticked_hours"], got["ran_hours"], got["did_not_run_hours"]) == (3, 3, 0), (
        "the hours after midnight were worked by the run that began the evening before")


# --- items 73 and 74: a resumed read -----------------------------------------------------------------------------


async def _running_read(session, began: datetime) -> MissionRun:
    entry = await missions.open_run(session, OWNER, missions.READ, started_by="schedule", summary="",
                                    started={"reading": True}, at=began)
    await session.flush()
    return entry


async def test_a_resume_past_lost_after_closes_at_once(js, monkeypatch):
    started: list[uuid.UUID] = []
    monkeypatch.setattr(boards_night, "start_in_background", lambda run_id, *a, **k: started.append(run_id))
    monkeypatch.setattr(settings, "run_schedule", True)
    await save_settings(OWNER, run_hours={"read_boards": schema.grid_of(range(1, 7))})
    async with db.session_factory()() as session:
        entry = await _running_read(session, _at(1, 30))
        await session.flush()
        await read_boards.KIND.recover(session, OWNER, _at(9, 0))  # block ended 07:00, grace to 07:30
        outcome = entry.outcome
        await session.commit()
    assert outcome == "failed", "past the end of its block and the grace: it is closed, not started and killed"
    assert started == []


async def test_a_resume_waits_while_search_activity_is_paused(js, monkeypatch):
    monkeypatch.setattr(boards_night, "start_in_background", lambda *a, **k: None)
    monkeypatch.setattr(settings, "run_schedule", True)
    await save_settings(OWNER, run_hours={"read_boards": schema.grid_of(range(1, 7))})
    async with db.session_factory()() as session:
        await schedule_gate.pause(session, OWNER)
        entry = await _running_read(session, _at(1, 30))
        await read_boards.KIND.recover(session, OWNER, _at(3, 0))
        assert entry.outcome == "running" and not (entry.started or {}).get("resumed"), (
            "it is left as it is for the first ticked hour of an unpaused grid")
        await session.rollback()


# --- item 61: the night is covered once the backup is written and checked ----------------------------------------

MORNING = datetime(2026, 11, 22, 8, 0, tzinfo=UTC)
LAST_NIGHT = "day:2026-11-22"


@pytest.fixture
def data_folder(js, monkeypatch, tmp_path):
    monkeypatch.setenv("RESUMEBOT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(night_backup, "utc_now", lambda: MORNING)
    monkeypatch.setattr(night_backup, "_running", None)
    monkeypatch.setattr(night_backup, "_failed_at", None)
    monkeypatch.setattr(night_backup, "_hold_until", None)
    return tmp_path


async def test_a_prune_failure_does_not_rewrite_the_backup(data_folder, monkeypatch):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER, settings={"run_hours": {
            m: schema.grid_of(range(1, 7)) for m in schema.NETWORK_MISSIONS}})
        await session.commit()

    def broken(*args, **kwargs):
        raise OSError("the folder is locked")

    monkeypatch.setattr(backups.files, "prune", broken)
    assert await night_backup.run(OWNER, LAST_NIGHT) is False
    async with db.read_session_factory()() as reader:
        assert await facts.get(reader, OWNER, night_backup.FACT) == LAST_NIGHT, "the written backup covers the night"
    made = sorted(p.name for p in (data_folder / "backups").iterdir())
    assert len(made) == 1
    monkeypatch.setattr(night_backup, "_failed_at", None)
    assert await night_backup.due(OWNER, MORNING + timedelta(hours=1, minutes=1)) is None, "no second write an hour on"


# --- item 60: the pre-night check is made once a night even when it cannot say so --------------------------------


async def test_the_pre_night_key_is_remembered_in_memory_when_saving_it_fails(js, monkeypatch):
    soon = datetime(2026, 11, 22, 0, 50, tzinfo=UTC)
    key = "2026-11-22T01:00:00+00:00"
    monkeypatch.setattr(pre_night, "_running", None)
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await session.commit()
    await save_settings(OWNER, run_hours=schema.default_run_hours())

    async def passing(owner):
        return []

    async def failing(*args, **kwargs):
        raise RuntimeError("database is busy")

    monkeypatch.setattr(pre_night, "check", passing)
    monkeypatch.setattr(facts, "put", failing)
    assert await pre_night.due(OWNER, soon) == key
    assert await pre_night.run(OWNER, key) is False
    assert await pre_night.due(OWNER, soon) is None, "the check was made: the next minute does not make it again"
    pre_night._checked.clear()


# --- item 62: the backup's deadline hold covers the catch-up's hand-out ------------------------------------------


async def test_the_backup_hold_bars_the_catch_ups_hand_out(js, monkeypatch):
    now = _at(23, 40)
    await save_settings(OWNER, run_hours={"analyse_finds": schema.grid_of(range(24))}, avoid_peak=False)
    async with db.session_factory()() as session:
        assert await availability.barred(session, OWNER, availability.Question.CATCH_UP, now=now) is None
        monkeypatch.setattr(night_backup, "_hold_until", now + timedelta(minutes=30))
        stop = await availability.barred(session, OWNER, availability.Question.CATCH_UP, now=now)
    assert stop is not None and stop.reason is availability.Reason.DAY

