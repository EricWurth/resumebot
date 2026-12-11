"""The owner's off hours: the pool starts work of its own only in the window (1 to 7 AM
unless the owner chose another), what the owner starts runs at any time, a search round the pool starts follows the
once-a-day rule for reads and titles as for the search, the shared browser's wake and the page's counts. Everything here
is made up."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app import db
from app.jobsearch import stages
from app.jobsearch.browser import queue as bq
from app.jobsearch.missions import core as missions
from app.jobsearch.missions import numbers as mission_numbers
from app.jobsearch.models import Opportunity, Packet, SearchRun
from app.jobsearch.pool import core as pool
from app.jobsearch.profile.schema import NETWORK_MISSIONS, Settings, grid_of
from app.jobsearch.research import analysis
from app.jobsearch.work import hours as night
from app.jobsearch.work import session_kinds
from app.jobsearch.writing import packets
from app.settings import settings
from app.sites.models import Site
from tests.builders import analysis_setup, browser_world
from tests.jobsearch.test_browser_work_pool import _role
from tests.jobsearch.test_pool_queue import KINDS, _asks, _count, _drafted
from tests.support import DEFAULT_OWNER as OWNER
from tests.support import OWNER as TESTER
from tests.support import committed, forget_asks, save_settings, ticked_except


def _at(hour: int, minute: int = 0) -> datetime:
    """An instant that is this local time in the test zone (UTC-4 in October)."""
    return datetime(2026, 10, 16, hour, minute, tzinfo=UTC) + timedelta(hours=4)


#: The missions of the grid that search (the schedule's reads of boards, the scout, the browser's queue, Follow up and
#: the mail): the ones a "by day" test shuts, while the research of the finds and of employers stay ticked, as they
#: are every hour by default (PRD 25.10).
SEARCHING = ("read_boards", "scout_boards", "read_browser", "followup", "read_mail")


def _hours(monkeypatch, inside: bool) -> None:
    """The clock reads the owner's off hours (the window the browser's queue still keeps to) and a ticked hour of every
    grid, or neither and a ticked hour of no searching grid (research stays open: its default grid ticks every hour)."""
    ticked = (lambda s, mission, now=None: True) if inside else ticked_except(*SEARCHING)
    monkeypatch.setattr(night, "in_ticked", ticked)


def _by_day(monkeypatch) -> None:
    """The pool is outside the owner's off hours (the tests are in them unless they say so)."""
    _hours(monkeypatch, False)


def _clock_is(monkeypatch, moment: datetime) -> None:
    """The window and the grid are read at `moment` whenever a call gives no time."""
    wrapped_ticked = night.in_ticked
    # the grids a new install starts with (the made-up profile ticks every hour)
    monkeypatch.setattr(
        night, "in_ticked", lambda s, mission, now=None: wrapped_ticked(Settings(), mission, now or moment))


async def test_outside_the_off_hours_the_pool_starts_only_the_decks_research_and_no_packet_or_search(js, monkeypatch):
    await analysis_setup()
    await _drafted(1)
    _by_day(monkeypatch)
    assert await _asks() == [session_kinds.ANALYSIS], "the deck's research is bounded: the pool starts it at any hour"
    assert await _count(Packet) == 0
    assert await _count(Opportunity, Opportunity.analysis_state.is_not(None)) == 1, "one job at a time"
    async with db.session_factory()() as session:  # the session that took it, and the next role queued behind it
        for role in (await session.scalars(select(Opportunity).where(Opportunity.analysis_state == "waiting"))).all():
            analysis.claim(role)
        await session.commit()
    assert await _asks(2) == [None, None], "no search, reader or employer round of the pool's own by day"
    assert await _count(SearchRun) == 0
    assert await _count(Packet) == 0, "and never a packet: only Go and Build now build one"


async def test_work_the_app_queued_in_the_off_hours_waits_for_the_next_window_by_day(js, monkeypatch):
    """The owner, 2026-10-17: every self-started worker keeps to the window (analysts and browser sessions the night
    had queued kept starting after 7 AM). A session at work finishes; nothing new of the app's starts."""
    await analysis_setup()
    assert await _asks() == [session_kinds.ANALYSIS]  # started at night: a session is told, none took it
    _by_day(monkeypatch)
    assert await _asks() == [session_kinds.ANALYSIS], "the deck's research is bounded and is handed out by day too"
    await committed(pool.owner_started_mission, TESTER, missions.ANALYSE)  # the owner's Run now on its mission
    assert await _asks() == [session_kinds.ANALYSIS]


async def test_by_day_a_packet_or_research_the_owner_asked_for_is_handed_out(js, monkeypatch):
    await analysis_setup()
    await _drafted(1)
    _by_day(monkeypatch)
    async with db.session_factory()() as session:
        role = (await session.scalars(select(Opportunity).where(Opportunity.status == stages.READY_TO_LAUNCH))).one()
        await packets.start(session, TESTER, role.id)  # the owner's own ask, from the role's card
        await session.commit()
    assert await _asks() == [session_kinds.SEAT]


async def test_by_day_every_lane_is_held_to_the_owners_limit_and_at_night_all_work(js, monkeypatch):
    await analysis_setup()
    assert await _asks() == [session_kinds.ANALYSIS]
    async with db.session_factory()() as session:
        assert await session_kinds.next_kind(session, TESTER, runner="session-3") == session_kinds.ANALYSIS, (
            "nights use all")
        await session.commit()
    _by_day(monkeypatch)
    await committed(pool.owner_started_mission, TESTER, missions.ANALYSE)
    async with db.session_factory()() as session:
        assert await session_kinds.next_kind(session, TESTER, runner="session-3") is None, "past the daytime limit of 1"
        assert await session_kinds.next_kind(session, TESTER, runner="session-1") == session_kinds.ANALYSIS


async def _queue_made() -> None:
    """The browser queue made again from the roles now (it is kept for a few minutes otherwise)."""
    async with db.session_factory()() as session:
        await bq.refresh(session, OWNER)
        await session.commit()


async def _pool_asks() -> str | None:
    async with db.session_factory()() as session:
        kind = await session_kinds.next_kind(session, OWNER)
        await session.commit()
    return kind


async def test_at_seven_fifty_eight_a_roles_source_and_read_items_wait_for_the_night_as_a_scan_does(js, monkeypatch):
    """No self-started browser work at 07:58. Changed 2026-11-04 (the owner: "backlog should wait
    until 1-7am", PRD 52.9): the items that get a role its original posting and its text, which the 2026-10-22 rule let
    go at any hour, keep to the off hours too, with the scans. The owner's own items do not (below)."""
    monkeypatch.setattr(settings, "timezone", "America/New_York")
    _clock_is(monkeypatch, _at(7, 58))
    await browser_world(extra_sites=False)
    assert await _pool_asks() is None, "a site's scan is scheduled: nothing for it at 07:58"
    await _role(1)  # a board role's original posting to find (a source item)
    await _role(2, link="https://careers.northwind2.test/jobs/2")  # a posting to read
    await _queue_made()
    assert await _pool_asks() is None, "a role's items are the backlog: nothing for them at 07:58 either"
    _clock_is(monkeypatch, _at(6, 58))
    assert await _pool_asks() == session_kinds.BROWSER_READER, "inside the window the night drains them"


async def test_at_seven_fifty_eight_a_starred_roles_source_item_is_handed_out(js, monkeypatch):
    """What the owner starred is theirs, not the backlog: sourcing it is handed out at any hour."""
    monkeypatch.setattr(settings, "timezone", "America/New_York")
    _clock_is(monkeypatch, _at(7, 58))
    await browser_world(extra_sites=False)
    await _role(1, favorited_at=datetime.now(UTC))
    await _queue_made()
    assert await _pool_asks() == session_kinds.BROWSER_READER


async def test_when_the_days_last_block_ends_the_health_line_says_what_was_left_and_why(js, monkeypatch):
    """The window of 1 to 7 AM is now the ticked hours of the missions that read the network (a night is one calendar
    day, the owner, 2026-11-28; PRD 25.10): the line is taken when the day's last block ends, not between two blocks."""
    monkeypatch.setattr(settings, "timezone", "America/New_York")
    await analysis_setup()
    await save_settings(TESTER, run_hours={m: grid_of([*range(1, 7), *range(9, 11)]) for m in NETWORK_MISSIONS})
    async with db.session_factory()() as session:
        assert not await pool.note_window(session, TESTER, _at(6, 55))
        assert not await pool.note_window(session, TESTER, _at(7, 0)), "a later block (9 to 11) of the day is to come"
        assert not await pool.note_window(session, TESTER, _at(9, 5))
        assert not await pool.note_window(session, TESTER, _at(10, 55))
        assert await pool.note_window(session, TESTER, _at(11, 0)), "taken as the day's last block ends"
        await session.commit()  # the lines are rows now: the schedule's loop commits them, and the page reads them
        assert not await pool.note_window(session, TESTER, _at(11, 5)), "once"
    monkeypatch.setattr(pool, "owner_today", lambda now=None: _at(11, 0).astimezone(pool.owner_zone()).date())
    async with db.session_factory()() as session:
        lines = {k["kind"]: k["health"] for k in await pool.listing(session, TESTER)}
    assert lines[pool.RESEARCHER].startswith("At 11:00 AM: 3 left"), lines[pool.RESEARCHER]
    assert lines[pool.WRITER].startswith("At 11:00 AM: none left"), "the pool queues no packet, so none is left"
    assert lines[pool.SEARCH].startswith("At 11:00 AM: ")


async def test_the_owners_run_now_works_at_any_hour(js, client, monkeypatch, knocks):
    await analysis_setup()
    _by_day(monkeypatch)
    ran = await client.post(f"{KINDS}/researcher/run")
    assert ran.json() == {"kind": "researcher", "queued": 3, "held": None}, "Run now is the owner's, whatever the hour"
    assert await _asks() == [session_kinds.ANALYSIS]
    assert knocks == [("researcher", "run_now")], "the first lane is woken at once: the lanes look only every 5 minutes"
    assert await _count(Opportunity, Opportunity.analysis_state == "waiting") == 3


async def test_run_now_knocks_nothing_when_it_queued_nothing(js, client, knocks):
    await analysis_setup()
    assert (await client.post(f"{KINDS}/writer/run")).json()["queued"] == 0
    assert knocks == []


async def test_by_day_the_pool_hands_out_a_scan_or_a_roles_backlog_item_only_when_asked(js, monkeypatch):
    """Changed 2026-11-04 (the owner: "backlog should wait until 1-7am", PRD 52.9): a role's source or read item the app
    queued by itself waits for the off hours like a scan; it was handed out unasked before. Run now (`ask_browser`)
    hands both out, and a role the owner starred needs no ask."""
    await browser_world(extra_sites=False)
    _by_day(monkeypatch)
    await _queue_made()  # the queue is made by the app's own pass, not by a look
    async with db.session_factory()() as session:
        assert await session_kinds.next_kind(session, OWNER) is None, "the scan waits for the off hours"
        await session.commit()
    await committed(pool.ask_browser, OWNER, pool.BROWSER_READER)
    async with db.session_factory()() as session:
        assert await session_kinds.next_kind(session, OWNER) == session_kinds.BROWSER_READER
    await forget_asks(OWNER)
    await _role(1)
    await _queue_made()
    async with db.session_factory()() as session:
        assert await session_kinds.next_kind(session, OWNER) is None, "a role's item, unasked: it waits for the night"
    await committed(pool.ask_browser, OWNER, pool.BROWSER_READER)
    async with db.session_factory()() as session:
        assert await session_kinds.next_kind(session, OWNER) == session_kinds.BROWSER_READER, "and Run now takes it"
    await forget_asks(OWNER)
    await _role(2, favorited_at=datetime.now(UTC))
    await _queue_made()
    async with db.session_factory()() as session:
        assert await session_kinds.next_kind(session, OWNER) == session_kinds.BROWSER_READER, "a star needs no ask"


async def test_by_day_the_pool_hands_out_the_mapping_of_a_site_the_owner_added_only_in_the_off_hours(js, monkeypatch):
    """Training a site the owner added went at any hour (the owner, 2026-11-04; narrowed 2026-11-22 to a site they
    added); since 2026-11-23 it waits like every map ("if i add a site, or ask you to add it, it waits until midnight.
    Thats the point of the timebox"; PRD 52.9), and since 2026-11-24 for the off hours: the map window is gone. A map
    of such a site is queued at priority 0."""
    await browser_world(extra_sites=False)
    async with db.session_factory()() as session:
        session.add(Site(owner=OWNER, url="https://jobs.otherboard.test/", kind="job_board", read_by="browser",
                         created_at=datetime.now(UTC), added_by="owner"))
        await session.commit()
    _by_day(monkeypatch)
    await _queue_made()
    _hours(monkeypatch, False)
    async with db.session_factory()() as session:
        assert await session_kinds.next_kind(session, OWNER) is None, "outside the off hours it waits"
    _hours(monkeypatch, True)
    async with db.session_factory()() as session:
        assert await session_kinds.next_kind(session, OWNER) == session_kinds.PATHFINDER


async def test_a_map_the_app_queued_itself_goes_in_the_off_hours_or_when_the_owner_runs_it(js, monkeypatch):
    """The owner, 2026-11-24: the map window is gone, a map step runs at any off hour. By day the maps the app queues
    itself wait, no try used; Run now on the pathfinder takes them at any hour."""
    monkeypatch.setattr(settings, "timezone", "America/New_York")

    def clock_is(hour: int, minute: int = 0) -> None:
        _clock_is(monkeypatch, _at(hour, minute))

    await browser_world(extra_sites=False)
    async with db.session_factory()() as session:
        session.add(Site(owner=OWNER, url="https://jobs.otherboard.test/", kind="job_board", read_by="browser",
                         created_at=datetime.now(UTC)))
        await session.commit()
    await _queue_made()
    clock_is(12)
    assert await _pool_asks() is None, "by day: the map waits"
    clock_is(3)
    assert await _pool_asks() == session_kinds.PATHFINDER, "at any off hour (here 3 AM): handed out"
    clock_is(12)
    await committed(pool.run_kind, OWNER, pool.PATHFINDER)
    assert await _pool_asks() == session_kinds.PATHFINDER, "the owner's Run now takes it at any hour"


def test_the_off_hours_are_not_a_number_on_the_missions_screen_and_the_map_window_is_not():
    names = [n.name for n in mission_numbers.NUMBERS[mission_numbers.PEAK]]
    assert "off_hours_start" not in names and "off_hours_end" not in names, "the grid replaced them (PRD 25.10)"
    assert "map_window_start" not in names and "map_window_hours" not in names


async def test_the_pool_queues_nothing_for_the_title_checker_since_the_title_pass_is_retired(js):
    async with db.session_factory()() as session:
        assert await pool.queue_kind(session, OWNER, pool.TITLE_CHECKER, manual=True) == 0, "the title pass is retired"


def test_the_nights_limits_and_schedules_start_as_the_audit_set_them():
    assert missions.kind_of(missions.ANALYSE).defaults["target"] == -1
    assert missions.check_settings(missions.SCOUT, {})["finish_by"] == "06:45"
    for key in (missions.ANALYSE, missions.RESEARCH):  # no finish time: the block's end stops them (PRD 25.10)
        assert missions.check_settings(key, {})["finish_by"] is None
    assert missions.kind_of(missions.READ).first(None).schedule == {"kind": "daily", "at": "01:00"}
    assert missions.check_settings(missions.ANALYSE, {"target": 150})["target"] == 150, "150 is within the bounds"


async def test_the_pages_waiting_counts_are_kept_for_a_while(js, monkeypatch):
    await analysis_setup()
    calls = []
    real = pool.waiting_counts

    async def counted(session, owner):
        calls.append(1)
        return await real(session, owner)

    monkeypatch.setattr(pool, "waiting_counts", counted)
    monkeypatch.setattr(pool, "COUNTS_FOR", timedelta(seconds=30))
    async with db.session_factory()() as session:
        first = await pool.listing(session, OWNER)
        again = await pool.listing(session, OWNER)
    assert len(calls) == 1 and [k["waiting"] for k in first] == [k["waiting"] for k in again]
    monkeypatch.setattr(pool, "COUNTS_FOR", timedelta(0))
    async with db.session_factory()() as session:
        await pool.listing(session, OWNER)
    assert len(calls) == 2, "with no keeping, every look works them out again"
