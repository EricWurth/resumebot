"""One night is one calendar day (the owner, 2026-11-28: "Can one night not be reframed to 24 hour window? Just one
calendar day?"; docs/PRD.md 25.10): the day's order is drawn once whatever blocks of ticked hours it has, the time
shared out over the sites is the day's, a read cut at a block's end goes on in the day's next block with what the
earlier one left, and the day's caps are one number. Fakes and a clock of the test's own; synthetic data only."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app import db
from app.jobsearch import actions
from app.jobsearch.fetch import groups
from app.jobsearch.missions import boards_night, record
from app.jobsearch.missions import core as missions
from app.jobsearch.missions.kinds import read_boards
from app.jobsearch.models import MissionRun
from app.jobsearch.postings import read_progress
from app.jobsearch.profile import schema
from app.settings import settings
from tests.support import OWNER, save_settings

#: The grids of the missions that read the network: 1 to 7 AM and 9 to 11 AM, two blocks in a day (the zone is UTC).
TWO_BLOCKS = {m: schema.grid_of([*range(1, 7), 9, 10]) for m in schema.NETWORK_MISSIONS}


@pytest.fixture(autouse=True)
def owner_in_utc(monkeypatch):
    monkeypatch.setattr(settings, "timezone", "UTC")


def _at(hour: int, minute: int = 0, day: int = 20) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=UTC)


# --- the day's block, and what a read has of it ---------------------------------------------------------------------


def test_a_read_has_what_is_left_of_its_block_and_not_the_whole_day():
    s = schema.Settings(run_hours=TWO_BLOCKS)
    assert groups.block_left(s, _at(2, 30)) == 4.5 * 3600, "the first block ends at 7"
    assert groups.block_left(s, _at(9, 15)) == 1.75 * 3600, "the second ends at 11"


def test_a_read_the_owner_starts_between_blocks_has_the_length_of_the_next_block():
    s = schema.Settings(run_hours=TWO_BLOCKS)
    assert groups.block_left(s, _at(8, 0)) == 2 * 3600, "the next block, 9 to 11, is two hours"
    assert groups.block_left(s, _at(12, 0)) == 6 * 3600, "the next block is tomorrow's, 1 to 7"


def test_a_block_that_never_ends_leaves_the_read_the_rest_of_the_day():
    every = schema.Settings(run_hours={m: schema.grid_of(range(24)) for m in schema.RUN_MISSIONS})
    assert groups.block_left(every, _at(20, 0)) == 4 * 3600


def test_a_read_ends_at_the_end_of_its_block_on_the_read_missions_own_grid():
    s = schema.Settings(run_hours={**TWO_BLOCKS, "read_boards": schema.grid_of(range(1, 5))})
    assert boards_night.read_ends(s, _at(2, 0)) == _at(5, 0), "the Read mission's grid, not the day's union"


# --- one night for the day ------------------------------------------------------------------------------------------


async def test_the_days_night_is_one_whatever_blocks_it_has_and_a_new_day_is_a_new_night(js, monkeypatch):
    await save_settings(OWNER, run_hours=TWO_BLOCKS)
    clock = [1000.0]
    monkeypatch.setattr(groups, "now", lambda: clock[0])
    groups._NIGHTS.clear()
    async with db.session_factory()() as session:
        first = await groups.begin(session, OWNER, _at(2, 0), ["system:a", "plain.test"])
        assert first.key == "2026-11-20" and first.end == 1000.0 + 5 * 3600, "the window is the first block's"
        order = first.sequence(["system:a", "plain.test", "other.test"])
        clock[0] += 7 * 3600  # the second block, at 9
        second = await groups.begin(session, OWNER, _at(9, 0), ["system:a"])
        assert second is first, "the day's order is drawn once"
        assert second.sequence(["system:a", "plain.test", "other.test"]) == order
        assert second.end == clock[0] + 2 * 3600 and second.began == clock[0], "the window is the second block's"
        assert second.planned == {} and second.pacer("system:a").end == second.end, "the plan is made again"
        clock[0] += 3600
        again = await groups.begin(session, OWNER, _at(9, 30), ["system:a"])
        assert again.end == second.end, "a second look inside the block makes no new window"
        tomorrow = await groups.begin(session, OWNER, _at(2, 0, day=21), ["system:a"])
        assert tomorrow is not first and tomorrow.key == "2026-11-21", "a new calendar day is a new night"


async def test_a_sites_share_is_taken_from_the_days_ticked_time_not_the_blocks(js, monkeypatch):
    """Was the time the night had left. The day's ticked hours still to come (5 in the first block, 2 in the second)
    are shared over the sites; what the read is given of it stops at its block's end (`polite.READ_BY`)."""
    await save_settings(OWNER, run_hours=TWO_BLOCKS)
    clock = [1000.0]
    monkeypatch.setattr(groups, "now", lambda: clock[0])
    groups._NIGHTS.clear()
    async with db.session_factory()() as session:
        night = await groups.begin(session, OWNER, _at(2, 0), ["plain.test"])
        night.add("one", "plain.test", "plain.test")
        night.add("two", "plain.test", "plain.test")
        assert night.seconds_for("one") == 7 * 3600 / 2, "seven ticked hours today, shared by two sites"
        clock[0] += 3600  # 3 AM
        assert night.seconds_for("one") == 6 * 3600 / 2
        night.done("two")
        assert night.seconds_for("one") == 6 * 3600, "what is left is the one site's"


# --- a read cut at its block's end goes on in the day's next block --------------------------------------------------


def _run(**started) -> MissionRun:
    return MissionRun(owner=OWNER, mission_id=uuid.uuid4(), started_by="schedule", outcome="done", started=started)


def test_a_read_a_block_cut_with_work_left_is_started_again_and_one_that_ran_out_of_work_is_not():
    kind = read_boards.KIND
    assert kind.starts_again(_run(block_cut=True)) and kind.continues(_run(block_cut=True))
    assert not kind.starts_again(_run(block_cut=False)), "a whole read is the day's"
    assert not kind.starts_again(_run(block_cut=True, board_only=True)), "a followed board's own part is no night's"
    failed = _run()
    failed.outcome = "failed"
    assert kind.starts_again(failed) and not kind.continues(failed)
    by_hand = _run(block_cut=True)
    by_hand.started_by = "you"
    assert not kind.starts_again(by_hand), "only the schedule's read is taken up by the schedule"


def test_a_read_that_left_a_board_paused_is_started_again_once_the_pause_has_ended():
    kind = read_boards.KIND
    ends = datetime.now(UTC) + timedelta(hours=1)
    waiting = _run(pause_ends=ends.isoformat())
    assert not kind.starts_again(waiting), "the pause is not over: the day's read stands"
    assert kind.continues(waiting), "the read that starts then goes on with what this one finished"
    over = _run(pause_ends=(datetime.now(UTC) - timedelta(minutes=1)).isoformat())
    assert kind.starts_again(over), "the first ticked hour after the pause reads the board, in its block"
    assert not kind.starts_again(_run(pause_ends="not a time")) and not kind.starts_again(_run())
    part = _run(pause_ends=(datetime.now(UTC) - timedelta(minutes=1)).isoformat(), board_only=True)
    assert not kind.starts_again(part), "a followed board's own part is no night's"


async def _read_run(session, at: datetime, **started) -> MissionRun:
    entry = await missions.open_run(session, OWNER, missions.READ, started_by="schedule", summary="", started=started,
                                    at=at)
    record.end(entry, "done", "Read.", at=at + timedelta(hours=1))
    await session.flush()
    return entry


async def test_the_next_block_goes_on_with_the_read_the_block_before_cut_and_a_new_day_begins_afresh(js, monkeypatch):
    kind = read_boards.KIND
    async with db.session_factory()() as session:
        cut = await _read_run(session, _at(5, 30), block_cut=True)
        mission = await missions.get(session, OWNER, missions.READ)
        monkeypatch.setattr(read_boards, "utc_now", lambda: _at(9, 5))
        start = await kind.start(session, OWNER, mission, "schedule")
        assert start.state["carry_from"] == str(cut.id), "the same day: it goes on with it"
        monkeypatch.setattr(read_boards, "utc_now", lambda: _at(1, 5, day=21))
        fresh = await kind.start(session, OWNER, mission, "schedule")
        assert "carry_from" not in fresh.state, "the next day's read begins afresh"


async def test_a_read_that_goes_on_has_the_sites_the_texts_and_the_counts_the_day_has_made(js):
    async with db.session_factory()() as session:
        earlier = await _read_run(session, _at(5, 30), block_cut=True, sites_done=["a", "b"], details_done=40,
                                  details_total=100, places_read=7,
                                  read_counts={"employers": 10, "new": 3, "seen": 50, "rests": ["slow down"],
                                               "faults": []})
        now = await missions.open_run(session, OWNER, missions.READ, started_by="schedule", summary="",
                                      started={"carry_from": str(earlier.id)}, at=_at(9, 5))
        await session.commit()
        entry_id = now.id
    token = read_progress.READ_RUN.set(entry_id)
    try:
        async with db.session_factory()() as session:
            await read_progress.reset(session)
        assert await read_progress.sites_done() == {"a", "b"}, "the day's boards are read once"
        assert await read_progress.details_before() == 47, "the day's number is one: 40 texts and 7 pages of places"
        assert await read_progress.carried()
        assert (await read_progress.counts_noted() or {}).get("new") == 3, "the day's counts, not the block's"
    finally:
        read_progress.READ_RUN.reset(token)


async def test_a_read_that_begins_afresh_forgets_what_an_earlier_one_held(js):
    async with db.session_factory()() as session:
        entry = await missions.open_run(session, OWNER, missions.READ, started_by="schedule", summary="",
                                        started={"sites_done": ["a"], "details_done": 9}, at=_at(1, 5))
        await session.commit()
        entry_id = entry.id
    token = read_progress.READ_RUN.set(entry_id)
    try:
        async with db.session_factory()() as session:
            await read_progress.reset(session)
        assert await read_progress.sites_done() == set() and await read_progress.details_before() == 0
        assert not await read_progress.carried()
    finally:
        read_progress.READ_RUN.reset(token)


async def test_every_block_of_the_day_may_take_a_cut_read_up_and_none_counts_as_a_second_try(js):
    """Was: at most three runs of a day left out (a failed read is tried three times). A block's cut is no failure: a
    day of five blocks takes a read up four times and the day's last start is the first run's."""
    async with db.session_factory()() as session:
        first = await _read_run(session, _at(1, 0), block_cut=True)
        for hour in (3, 5, 7, 9, 11):
            await _read_run(session, _at(hour, 0), block_cut=True)
        mission = await missions.get(session, OWNER, missions.READ)
        last = await missions._last_started(session, mission, _at(13, 0))
        assert first.id is not None and last is None, "every cut run is left out: none of the day's runs is the day's"


async def test_a_failed_read_is_still_tried_three_times_a_day_and_no_more(js):
    async with db.session_factory()() as session:
        runs = []
        for hour in (1, 2, 3, 4, 5):
            entry = await missions.open_run(session, OWNER, missions.READ, started_by="schedule", summary="",
                                            started={}, at=_at(hour, 0))
            record.end(entry, "failed", "No.", at=_at(hour, 30))
            runs.append(entry)
        await session.flush()
        mission = await missions.get(session, OWNER, missions.READ)
        last = await missions._last_started(session, mission, _at(13, 0))
        assert last == _at(2, 0), "the three latest failed starts are left out, so the run before them is the day's"


# --- the day's caps are one number ----------------------------------------------------------------------------------


async def test_the_careers_pages_and_the_boards_searches_of_the_day_are_made_once(js, monkeypatch):
    """A read that goes on with the day's (`carry_from`) makes no careers-page read and no board-feed search: they are
    the day's, made by the read before it (docs/PRD.md 25.10)."""
    async with db.session_factory()() as session:
        entry = await missions.open_run(session, OWNER, missions.READ, started_by="schedule", summary="",
                                        started={"carry_from": str(uuid.uuid4())}, at=_at(9, 5))
        await session.commit()
        entry_id = entry.id
    token = read_progress.READ_RUN.set(entry_id)
    try:
        monkeypatch.setattr(actions.site_registry, "board_reader", lambda kind: object())
        got = await actions.read_board_feed(None, None, {"owner": OWNER})
        assert got["searches"] == 0 and got["requests"] == 0, "no search is made again"
    finally:
        read_progress.READ_RUN.reset(token)


# --- the day is the searching missions' union, never research's every hour (the audit of 2.44.0) ------------------


def test_the_day_is_the_hours_that_search_when_research_ticks_every_hour():
    from app.jobsearch.work import hours

    s = schema.Settings()  # the defaults: searching 1 to 7 AM, research and analysis at every hour
    assert hours.ticked_in_day(s, hours.DAY, hours.day_of(_at(2))) == 6 * 3600
    assert hours.last_block_end(s, hours.DAY, hours.day_of(_at(2))) == _at(7, 0), "the backup is due after the morning"


def test_the_budgets_share_at_two_in_the_morning_is_of_the_six_hour_block_not_of_24_hours():
    from app.jobsearch.pool import budget

    s = schema.Settings()
    _, span, gone = budget._day(s, _at(2, 0))
    assert span == timedelta(hours=6) and gone == timedelta(hours=1)
