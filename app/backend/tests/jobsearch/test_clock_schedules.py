"""The schedules read the clock as instants in the owner's zone: a scheduled night found due
after its time is skipped, the repeated hour of fall-back night is read once, windows are counted in elapsed time,
recipe health days are the owner's, a zone-less time is UTC, a refusal's stop counts from the refusal, the night's
quotas count from the night's start, and a `Retry-After` date is read. Everything here is made up: the zones are far
from UTC, and the fall-back date is the real one of the zone."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app import db
from app.inbox import service as inbox
from app.jobsearch.browser.recipes import live as recipe_live
from app.jobsearch.fetch import polite
from app.jobsearch.missions import core as missions
from app.jobsearch.models import Mission, MissionChange, MissionRun
from app.jobsearch.pool import budget
from app.jobsearch.pool import core as pool
from app.jobsearch.profile.schema import NETWORK_MISSIONS, Settings, default_run_hours, grid_of
from app.jobsearch.work import hours as night
from app.models.work import Task
from app.settings import settings
from app.sites.models import SiteRecipe
from tests.support import DEFAULT_OWNER as OWNER
from tests.support import load_profile, save_settings

#: Fall-back night in Auckland, 2026-04-05: at 03:00 NZDT (+13) the clocks go back to 02:00 NZST (+12), so 02:00 to
#: 02:59 happens twice: the first pass is 13:00Z to 13:59Z on the 4th, the second 14:00Z to 14:59Z.
FALL = "Pacific/Auckland"


def utc(day: int, hour: int, minute: int = 0, month: int = 4) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=UTC)


@pytest.fixture
def fall_zone(monkeypatch):
    monkeypatch.setattr(settings, "timezone", FALL)


# --- a late scheduled night is skipped ------------------------------------------------------------------


async def _scout(session):
    await load_profile(session, OWNER)
    await session.commit()
    await save_settings(OWNER, run_hours=default_run_hours())  # the made-up profile ticks every hour
    await missions.ensure(session, OWNER)
    return await session.scalar(select(Mission).where(Mission.owner == OWNER, Mission.key == missions.SCOUT))


async def test_a_scout_run_found_due_late_is_started_not_skipped_and_its_finish_time_counts_from_that_start(
        js, monkeypatch):
    """Whether the clock reads a ticked hour is the pass's gate (`core.waits_for_its_hours`), so a run that is due is
    found in one: it starts, whatever time of day its slot was (PRD 25.10: the slot is never lost)."""
    monkeypatch.setattr(settings, "timezone", "UTC")
    async with db.session_factory()() as session:
        scout = await _scout(session)
        kind = missions.kind_of(missions.SCOUT)
        due = utc(7, 1, month=10)
        assert await kind.hold(session, OWNER, scout, utc(7, 8, 5, month=10), due) is None, "past 06:45: no skip"
        assert await kind.hold(session, OWNER, scout, utc(7, 6, 50, month=10), due) is None
        assert await kind.hold(session, OWNER, scout, utc(7, 5, 0, month=10), due) is None


async def test_the_pass_outside_the_scouts_hours_waits_and_writes_nothing_so_the_slot_is_not_lost(js, monkeypatch):
    monkeypatch.setattr(settings, "timezone", "UTC")
    now = utc(7, 8, 5, month=10)  # the scout's grid ticks 1 to 6 AM
    async with db.session_factory()() as session:
        scout = await _scout(session)
        scout.state, scout.checked_at = "on", utc(6, 12, month=10)
        await session.commit()
        await missions.schedule_pass(session, OWNER, now=now)
        await session.commit()
        runs = (await session.scalars(select(MissionRun).where(MissionRun.mission_id == scout.id))).all()
        scout = await session.get(Mission, scout.id)
        assert list(runs) == [], "no run: nothing is recorded as skipped or failed"
        assert scout.checked_at == utc(6, 12, month=10), "the look is not moved: a skip used to eat the day's slot"
        assert await missions.due(session, scout, now), "still due: it starts at the first ticked hour"


# --- the repeated hour ---------------------------------------------------------------------------------


def test_a_finish_time_inside_the_repeated_hour_is_the_next_pass_through_it_never_a_past_instant(fall_zone):
    assert night.finish_moment(utc(4, 13, 10), "02:30") == utc(4, 13, 30), "02:10 NZDT: the first 02:30 is ahead"
    assert night.finish_moment(utc(4, 14, 10), "02:30") == utc(4, 14, 30), "02:10 NZST: only the second is ahead"
    assert night.finish_moment(utc(4, 14, 40), "02:30") == utc(5, 14, 30), "past both: the next day's 02:30 NZST"


def test_a_daily_time_inside_the_repeated_hour_runs_once_that_day(fall_zone):
    schedule = {"kind": "daily", "at": "02:30"}
    assert missions.next_time(schedule, utc(3, 13, 30), utc(3, 20)) == utc(4, 13, 30)
    assert missions.next_time(schedule, utc(4, 13, 30), utc(4, 20)) == utc(5, 14, 30), "not again an hour later"
    assert missions.next_time(schedule, utc(4, 14, 10), utc(4, 20)) == utc(5, 14, 30), "a start in the second pass"


# --- a window is counted in elapsed time --------------------------------------------------------------


def test_the_budgets_day_holds_the_elapsed_ticked_time_on_the_day_the_clocks_change(fall_zone):
    """Was the off-hours window (01:00 to 07:00: 7 elapsed hours on fall-back night, 5 on spring-forward night). The
    budget is spread over the day's ticked hours (a night is one calendar day, PRD 25.10): the same hours are ticked
    and the same elapsed time is counted, from the day's own midnight."""
    s = Settings(run_hours={m: grid_of(range(1, 7)) for m in NETWORK_MISSIONS})
    # fall back: 01:00 to 07:00 is 6 wall hours and 7 elapsed; at 03:00 NZST, 3 ticked hours have gone (1, 2, 2 again)
    assert budget._day(s, utc(4, 15)) == (utc(4, 11), timedelta(hours=7), timedelta(hours=3))
    # the day that holds the clocks' other change: spring forward, 02:00 NZST becomes 03:00 NZDT
    assert budget._day(s, datetime(2026, 9, 26, 16, tzinfo=UTC)) == (
        datetime(2026, 9, 26, 12, tzinfo=UTC), timedelta(hours=5), timedelta(hours=3))


# --- recipe health days are the owner's ----------------------------------------------------------------


async def test_a_recipe_reads_day_is_the_owners_day_not_the_utc_date(js, monkeypatch):
    monkeypatch.setattr(settings, "timezone", "Pacific/Kiritimati")  # UTC+14
    async with db.session_factory()() as session:
        row = SiteRecipe(owner=OWNER, site_id=None, host="jobs.example.test", version=1, recipe={}, state="live",
                         created_at=utc(7, 1, month=10))
        session.add(row)
        await session.flush()
        await recipe_live.note_posting_read(session, row.id, True, now=utc(7, 23, 30, month=10))
        assert [h["day"] for h in row.health] == ["2026-10-08"], "23:30Z is already the 8th at UTC+14"


# --- a time with no zone is UTC, and the owner reads their own zone -----------------------------


async def test_the_inbox_history_reads_a_before_with_no_zone_as_utc(js):
    async with db.session_factory()() as session:
        for hours in (1, 3):
            session.add(Task(owner=OWNER, kind="decision", title=f"t{hours}", state="done", assignee="owner",
                             done_at=utc(7, 12, month=10) - timedelta(hours=hours), created_at=utc(1, 0, month=10)))
        await session.commit()
        out = await inbox.history(session, OWNER, datetime(2026, 10, 7, 10, 0), 20)  # no zone: 10:00Z
        assert [i["title"] for i in out["items"]] == ["t3"]
        again = await inbox.history(session, OWNER, utc(7, 10, month=10), 20)
        assert [i["title"] for i in again["items"]] == ["t3"]


async def test_a_pause_until_a_time_with_no_zone_is_utc_and_says_it_in_the_owners_zone(js, monkeypatch):
    monkeypatch.setattr(settings, "timezone", "Pacific/Pago_Pago")  # UTC-11
    until = datetime(2999, 1, 2, 3, 0)
    async with db.session_factory()() as session:
        scout = await _scout(session)
        await missions.pause(session, scout, by="owner", until=until)
        assert scout.paused_until == until.replace(tzinfo=UTC)
        notes = (await session.scalars(select(MissionChange).where(MissionChange.mission_id == scout.id))).all()
    assert notes[-1].what == "Paused until Jan 1, 4:00 PM.", notes[-1].what


# --- a refusal's stop counts from the refusal ---------------------------------------------------------




# --- the night's quotas, and the page counts' clock ---------------------------------------------


async def test_the_nights_quota_counts_from_the_start_of_the_owners_day(js, monkeypatch):
    """Was the start of the off-hours window (01:00): a night is one calendar day now (PRD 25.10), so the quotas count
    from the owner's midnight, and never from 24 hours back."""
    monkeypatch.setattr(settings, "timezone", "UTC")
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        monkeypatch.setattr(pool, "utc_now", lambda: utc(8, 1, 30, month=10))
        assert await pool._day_began(session, OWNER) == utc(8, 0, month=10), "not 24 hours back (01:30 the 7th)"
        monkeypatch.setattr(pool, "utc_now", lambda: utc(8, 15, month=10))
        assert await pool._day_began(session, OWNER) == utc(8, 0, month=10), "through the day it is this day's"


async def test_the_page_counts_are_kept_by_the_monotonic_clock_not_the_wall_clock(monkeypatch):
    monkeypatch.setattr(pool, "COUNTS_FOR", timedelta(seconds=30))
    pool._counts.clear()
    made = []
    ticks = [500.0]

    async def counts(session, owner):
        made.append(1)
        return {"x": len(made)}

    async def no_ask(session, owner):
        return None  # the owner asked for nothing: the ask row is not what this test is about

    monkeypatch.setattr(pool, "_latest_ask", no_ask)
    monkeypatch.setattr(pool, "waiting_counts", counts)
    monkeypatch.setattr(pool.time, "monotonic", lambda: ticks[0])
    monkeypatch.setattr(pool, "utc_now", lambda: utc(1, 0) - timedelta(days=ticks[0]))  # the wall clock jumps back
    assert await pool._page_counts(None, OWNER) == {"x": 1}
    ticks[0] += 10
    assert await pool._page_counts(None, OWNER) == {"x": 1}, "10 seconds on: kept, whatever the wall clock did"
    ticks[0] += 25
    assert await pool._page_counts(None, OWNER) == {"x": 2}
    pool._counts.clear()


# --- a Retry-After date ---------------------------------------------------------------------------------


def test_retry_after_reads_seconds_an_http_date_and_what_it_cannot_read():
    now = datetime(2026, 10, 7, 12, 0, 0, tzinfo=UTC)
    assert polite.retry_after("30", 5.0, now) == 30.0
    assert polite.retry_after("Wed, 07 Oct 2026 12:02:00 GMT", 5.0, now) == 120.0
    assert polite.retry_after("Wed, 07 Oct 2026 11:00:00 GMT", 5.0, now) == 0.0, "a date already past: no wait"
    assert polite.retry_after("-4", 5.0, now) == 0.0
    assert polite.retry_after(None, 5.0, now) == 5.0
    assert polite.retry_after("soon", 5.0, now) == 5.0
    assert polite.retry_after("nan", 5.0, now) == 5.0




async def test_an_every_n_hours_scout_is_never_skipped_for_the_hour_or_a_passed_finish_time(
        js, monkeypatch):
    monkeypatch.setattr(settings, "timezone", "UTC")
    async with db.session_factory()() as session:
        scout = await _scout(session)
        scout.schedule = {"kind": "every", "hours": 1}
        kind = missions.kind_of(missions.SCOUT)
        assert await kind.hold(session, OWNER, scout, utc(7, 14, 0, month=10), utc(7, 13, 0, month=10)) is None
        assert await kind.hold(session, OWNER, scout, utc(8, 7, 0, month=10), utc(8, 5, 0, month=10)) is None


# --- a night's read that failed inside the window is started again -----------------------------------------------


async def _read_with_runs(session, *runs, by="schedule", board_only=False, state=None):
    """The night's read, daily at 01:00, with these runs (start, end, outcome) on October 7th, window 01:00 to 07:00."""
    await load_profile(session, OWNER)
    await missions.ensure(session, OWNER)
    read = await session.scalar(select(Mission).where(Mission.owner == OWNER, Mission.key == missions.READ))
    for started, ended, outcome in runs:
        session.add(MissionRun(owner=OWNER, mission_id=read.id, started_by=by, started_at=started, ended_at=ended,
                               outcome=outcome, summary="",
                               started={"board_only": True} if board_only else dict(state or {})))
        read.checked_at = started  # what `start` does
    await session.flush()
    return read


async def test_a_read_that_failed_inside_the_window_is_not_that_nights_run_and_starts_again(js, monkeypatch):
    monkeypatch.setattr(settings, "timezone", "UTC")
    async with db.session_factory()() as session:
        read = await _read_with_runs(session, (utc(7, 1, 0, 10), utc(7, 1, 20, 10), "failed"))
        assert await missions.due(session, read, utc(7, 1, 30, 10)), "failed at 01:20, so it starts again at 01:30"
        assert await missions.due(session, read, utc(7, 6, 59, 10)), "at any look until the window ends"


async def test_a_failed_read_counts_for_its_own_calendar_day_only(js, monkeypatch):
    """A day is one calendar day (PRD 25.10, the owner, 2026-11-28). A read that failed on the 7th, whatever the hour it
    ended at, is not that day's run: it is due again (the grid says when it may start), and the 8th's slot is a fresh
    one."""
    monkeypatch.setattr(settings, "timezone", "UTC")
    async with db.session_factory()() as session:
        read = await _read_with_runs(session, (utc(7, 6, 50, 10), utc(7, 7, 10, 10), "failed"))
        assert await missions.due(session, read, utc(7, 7, 15, 10)), "ended at 07:10 the same day: due again"
        await session.commit()
    async with db.session_factory()() as session:
        read = await session.scalar(select(Mission).where(Mission.key == missions.READ))
        assert not await missions.due(session, read, utc(8, 0, 30, 10)), "the 8th's own slot is 01:00"
        assert await missions.due(session, read, utc(8, 1, 5, 10))


async def test_a_read_that_keeps_failing_is_started_again_only_a_few_times_a_day(js, monkeypatch):
    monkeypatch.setattr(settings, "timezone", "UTC")
    async with db.session_factory()() as session:
        runs = [(utc(7, 1, 10 * i, 10), utc(7, 1, 10 * i + 5, 10), "failed") for i in range(missions.RESTARTS_A_DAY)]
        read = await _read_with_runs(session, *runs)
        assert await missions.due(session, read, utc(7, 3, 0, 10)), "two failures, then a third is allowed"
        read = await _read_with_runs(session, (utc(7, 2, 0, 10), utc(7, 2, 5, 10), "failed"))
        assert not await missions.due(session, read, utc(7, 3, 0, 10)), "after the allowed starts, the day is spent"


async def test_a_manual_or_board_only_failure_or_another_mission_does_not_start_the_read_again(js, monkeypatch):
    monkeypatch.setattr(settings, "timezone", "UTC")
    failed = (utc(7, 1, 0, 10), utc(7, 1, 20, 10), "failed")
    async with db.session_factory()() as session:
        read = await _read_with_runs(session, failed, by="owner")
        assert not await missions.due(session, read, utc(7, 1, 30, 10))
    async with db.session_factory()() as session:
        read = await session.scalar(select(Mission).where(Mission.key == missions.READ))
        for run in (await session.scalars(select(MissionRun))).all():
            await session.delete(run)
        await session.flush()
        read = await _read_with_runs(session, failed, board_only=True)
        assert not await missions.due(session, read, utc(7, 1, 30, 10))


async def test_a_scheduled_read_skipped_for_the_connection_is_not_that_days_run_and_starts_again(js, monkeypatch):
    """Found in the 2026-12-01 code review (night-read-04): a tunnel blip at the first look skipped the whole day. The
    read waits for the tunnel (PRD 28.14); it is not cancelled for a day, and the day's restarts bound it."""
    monkeypatch.setattr(settings, "timezone", "UTC")
    async with db.session_factory()() as session:
        read = await _read_with_runs(session, (utc(7, 1, 0, 10), utc(7, 1, 0, 10), "skipped"), state={"egress": True})
        assert await missions.due(session, read, utc(7, 1, 30, 10)), "skipped for the connection at 01:00: due again"
        read = await _read_with_runs(session, *[(utc(7, 1, i, 10), utc(7, 1, i, 10), "skipped") for i in range(1, 4)],
                                     state={"egress": True})
        assert not await missions.due(session, read, utc(7, 3, 0, 10)), "the day's restarts are spent"


async def test_a_scheduled_scout_skipped_for_an_open_search_stays_due_however_many_passes_it_waits(js, monkeypatch):
    """Found in the 2026-12 hunt (B17): the pass skips the scout every five minutes while a search is open, and the
    fifth skip pushed the oldest out of the restarts' window, so the day's scout was spent. A wait for a search is
    bounded by the search, not by a count of passes."""
    monkeypatch.setattr(settings, "timezone", "UTC")
    async with db.session_factory()() as session:
        scout = await _scout(session)
        scout.state = "on"
        for i in range(5):
            when = utc(7, 1, 5 * i, 10)
            session.add(MissionRun(owner=OWNER, mission_id=scout.id, started_by="schedule", started_at=when,
                                   ended_at=when, outcome="skipped", summary="a search is already running",
                                   started={"search_running": True}))
            scout.checked_at = when
        await session.flush()
        last = await missions._last_started(session, scout, utc(7, 1, 30, 10))
        assert last is None or last < utc(7, 0, 0, 10), "the skips are the day's run"
        assert await missions.due(session, scout, utc(7, 1, 30, 10)), "the scout is due again when the search ends"
