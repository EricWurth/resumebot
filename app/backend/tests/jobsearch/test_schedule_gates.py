"""Nothing the schedule starts runs outside ticked hours (docs/PRD.md 25.10, the owner, 2026-11-28: "nothing scheduled
runs outside ticked hours"), and "Pause search activity": the gates of the missions, the pool's rungs and pull, the
mail, a site's learning, what the owner adds, the check of the tunnel, the pre-check of Go, the work queue's description
reads and the catch-up. What the owner starts himself runs at any hour. The clock is injected; everything here is made
up."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import stages
from app.jobsearch.loops import schedule
from app.jobsearch.missions import core as missions
from app.jobsearch.missions import start_offset
from app.jobsearch.models import Mission, MissionRun, Opportunity
from app.jobsearch.pool import pull
from app.jobsearch.profile.schema import Settings, default_run_hours, grid_of
from app.jobsearch.work import hours as night
from app.jobsearch.work import schedule_gate, session_kinds
from app.jobsearch.work.queue import handlers
from app.settings import settings
from tests.support import DEFAULT_OWNER as OWNER
from tests.support import EVERY_HOUR, load_profile, save_settings, ticked_except

#: A Wednesday, 03:00 UTC, in the owner's zone (UTC here): inside the 1 to 7 AM grids, outside the mail's (5 and 17).
THREE = datetime(2026, 11, 25, 3, 0, tzinfo=UTC)
NOON = THREE.replace(hour=12)


@pytest.fixture(autouse=True)
def _utc(monkeypatch):
    monkeypatch.setattr(settings, "timezone", "UTC")
    monkeypatch.setattr(start_offset, "draw", lambda: 0)


def _grids(**by_mission) -> Settings:
    """The made-up settings with these missions' grids ticking these hours every day (the rest as they start)."""
    return Settings(run_hours={m: grid_of(hours) for m, hours in by_mission.items()})


# --- the one gate ---------------------------------------------------------------------------------------------------


def test_a_rung_is_open_in_a_ticked_hour_of_its_own_grid_and_the_owners_own_rungs_have_none():
    s = Settings()  # the default grids: search, reads and the browser 1 to 6; research and analysis every hour
    assert schedule_gate.rung_open(s, "search", THREE) and not schedule_gate.rung_open(s, "search", NOON)
    assert schedule_gate.rung_open(s, "browser", THREE) and not schedule_gate.rung_open(s, "browser", NOON)
    assert schedule_gate.rung_open(s, "map", THREE) and not schedule_gate.rung_open(s, "map", NOON)
    assert schedule_gate.rung_open(s, "employer_research", NOON) and schedule_gate.rung_open(s, "analysis", NOON)
    assert schedule_gate.rung_open(s, "mail", THREE.replace(hour=5)) and not schedule_gate.rung_open(s, "mail", THREE)
    assert schedule_gate.rung_open(s, "your_packets", NOON) and schedule_gate.rung_open(s, "launch", NOON)


def test_follow_up_is_a_searching_mission_so_its_hour_opens_the_maps_and_a_sites_learning():
    assert "followup" in schedule_gate.SEARCHING
    s = _grids(read_boards=[], scout_boards=[], read_browser=[], followup=[3])
    assert schedule_gate.rung_open(s, "map", THREE) and schedule_gate.rung_open(s, "site_learning", THREE)
    assert not schedule_gate.rung_open(s, "map", NOON)


def test_a_peak_cell_does_not_open_a_rung_of_claude_work_but_the_mail_is_not_masked():
    s = Settings(avoid_peak=True, **EVERY_HOUR)  # peak: weekdays 5 to 11 Pacific, 13:00 to 19:00 UTC in November
    peak = THREE.replace(hour=15)
    assert not schedule_gate.rung_open(s, "analysis", peak) and not schedule_gate.rung_open(s, "search", peak)
    assert schedule_gate.rung_open(s, "mail", peak), "reading the mail needs no Claude"


async def test_search_activity_is_paused_and_resumed_by_one_fact_and_holds_the_schedule_alone(js):
    async with db.session_factory()() as session:
        s = Settings(**EVERY_HOUR)
        assert not await schedule_gate.paused(session, OWNER)
        assert await schedule_gate.running(session, OWNER, s, "read_boards", NOON)
        assert await schedule_gate.pause(session, OWNER, NOON) is True
        assert await schedule_gate.pause(session, OWNER, NOON) is False, "already paused"
        assert await schedule_gate.since(session, OWNER) == NOON
        assert not await schedule_gate.running(session, OWNER, s, "read_boards", NOON)
        assert schedule_gate.ticked(s, "read_boards", NOON), "the grid itself is not touched"
        assert await schedule_gate.resume(session, OWNER) is True
        assert await schedule_gate.resume(session, OWNER) is False
        assert await schedule_gate.running(session, OWNER, s, "read_boards", NOON)


# --- the missions ---------------------------------------------------------------------------------------------------


async def _the_default_grids() -> None:
    """The made-up profile ticks every hour of every grid (`support.PROFILE`); these tests want the grids a new install
    starts with."""
    await save_settings(OWNER, run_hours=default_run_hours())


async def _read() -> Mission:
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await session.commit()
    await _the_default_grids()
    async with db.session_factory()() as session:
        await missions.ensure(session, OWNER)
        read = await session.scalar(select(Mission).where(Mission.owner == OWNER, Mission.key == missions.READ))
        read.checked_at = THREE - timedelta(days=1)
        await session.commit()
        return read


async def test_a_scheduled_start_outside_the_missions_ticked_hours_waits_and_writes_nothing(js, monkeypatch):
    started: list = []
    from app.jobsearch.missions import boards_night

    monkeypatch.setattr(boards_night, "start_in_background", lambda *a: started.append(a))
    read = await _read()
    async with db.session_factory()() as session:
        mission = await session.get(Mission, read.id)
        assert await missions.start(session, OWNER, mission, "schedule", now=NOON) is None, "12:00: no tick of 1 to 6"
        assert mission.checked_at == THREE - timedelta(days=1), "no look is written, so the day's slot is not eaten"
        assert await session.scalar(select(MissionRun)) is None and started == []
        assert await missions.due(session, mission, NOON), "still due: it starts at the first ticked hour"
        run = await missions.start(session, OWNER, mission, "schedule", now=THREE)
        await session.commit()
    assert run is not None and run.outcome == "running", "03:00 is ticked"


async def test_what_the_owner_starts_runs_at_any_hour_and_the_sweep_has_no_grid(js, monkeypatch):
    from app.jobsearch import actors
    from app.jobsearch.missions import boards_night

    monkeypatch.setattr(boards_night, "start_in_background", lambda *a: None)
    read = await _read()
    await save_settings(OWNER, run_hours={m: grid_of([]) for m in ("read_boards", "scout_boards")})
    async with db.session_factory()() as session:
        mission = await session.get(Mission, read.id)
        assert await missions.waits_for_its_hours(session, OWNER, mission, THREE), "an empty grid: it never starts"
        ran = await missions.run_now(session, OWNER, mission, by=actors.YOU)
        sweep = await session.scalar(select(Mission).where(Mission.owner == OWNER, Mission.key == missions.SWEEP))
        assert not await missions.waits_for_its_hours(session, OWNER, sweep, NOON), "housekeeping runs at any hour"
        await session.commit()
    assert ran.run["outcome"] == "running"


async def test_a_paused_schedule_starts_nothing_and_a_run_in_flight_stops_after_its_current_item(js, monkeypatch):
    from app.jobsearch.missions import boards_night

    monkeypatch.setattr(boards_night, "start_in_background", lambda *a: None)
    read = await _read()
    await save_settings(OWNER, **EVERY_HOUR)
    stopped: list = []
    async with db.session_factory()() as session:
        mission = await session.get(Mission, read.id)
        run = await missions.start(session, OWNER, mission, "schedule", now=THREE)
        assert run is not None and run.outcome == "running"
        kind = missions.kind_of(missions.READ)

        async def settle(session, entry):
            return None

        monkeypatch.setattr(kind, "settle", settle)  # the run is not the read task's own: leave it as it is

        async def stop(session, entry, why, note=""):
            stopped.append(why)
            return True

        monkeypatch.setattr(kind, "stop", stop)
        await missions.advance(session, OWNER, mission, run, False, THREE + timedelta(minutes=5))
        assert stopped == [], "running: it goes on"
        await schedule_gate.pause(session, OWNER, THREE)
        await missions.advance(session, OWNER, mission, run, False, THREE + timedelta(minutes=10))
        assert stopped == ["finish"], "paused: it stops after the item it is on"
        assert await missions.start(session, OWNER, mission, "schedule", now=THREE) is None, "and none starts"


async def test_a_scheduled_run_stops_at_the_end_of_the_block_it_began_in_but_the_owners_does_not(js, monkeypatch):
    from app.jobsearch.missions import boards_night

    monkeypatch.setattr(boards_night, "start_in_background", lambda *a: None)
    read = await _read()  # the grid ticks 1 to 6: the block ends at 07:00
    stopped: list = []
    async with db.session_factory()() as session:
        kind = missions.kind_of(missions.READ)

        async def stop(session, entry, why, note=""):
            stopped.append(entry.started_by)
            return True

        async def settle(session, entry):
            return None

        monkeypatch.setattr(kind, "stop", stop)
        monkeypatch.setattr(kind, "settle", settle)
        mission = await session.get(Mission, read.id)
        run = await missions.start(session, OWNER, mission, "schedule", now=THREE)
        assert run is not None
        run.started_at = THREE
        await missions.advance(session, OWNER, mission, run, False, THREE.replace(hour=6, minute=59))
        assert stopped == []
        await missions.advance(session, OWNER, mission, run, False, THREE.replace(hour=7))
        assert stopped == ["schedule"], "07:00: the block is over"
        run.started_by = "owner"
        await missions.advance(session, OWNER, mission, run, False, THREE.replace(hour=9))
        assert stopped == ["schedule"], "a run the owner started is not cut by a block"


async def test_the_mail_and_the_apply_tabs_run_once_in_each_ticked_hour(js, monkeypatch):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await session.commit()
    await _the_default_grids()
    async with db.session_factory()() as session:
        await missions.ensure(session, OWNER)
        mail = await session.scalar(select(Mission).where(Mission.owner == OWNER, Mission.key == missions.READ_MAIL))
        mail.state, mail.checked_at = "on", THREE - timedelta(days=2)
        await session.commit()
        five, six = THREE.replace(hour=5, minute=10), THREE.replace(hour=6, minute=10)
        assert await missions.due(session, mail, five), "an hour the mail's grid ticks (5 AM), nothing yet this hour"
        mail.checked_at = five
        assert not await missions.due(session, mail, five + timedelta(minutes=20)), "once in the hour"
        assert await missions.waits_for_its_hours(session, OWNER, mail, six), "6 AM is not ticked"
        seventeen = THREE.replace(hour=17, minute=5)
        assert not await missions.waits_for_its_hours(session, OWNER, mail, seventeen)
        assert await missions.due(session, mail, seventeen), "and again in the next ticked hour"


async def test_a_paused_schedule_makes_the_pass_start_nothing_at_all(js, monkeypatch):
    read = await _read()
    await save_settings(OWNER, **EVERY_HOUR)
    async with db.session_factory()() as session:
        await schedule_gate.pause(session, OWNER, THREE)
        await session.commit()
    async with db.session_factory()() as session:
        await missions.schedule_pass(session, OWNER, now=THREE)
        await session.commit()
        assert await session.scalar(select(MissionRun).where(MissionRun.mission_id == read.id)) is None


async def test_the_five_minute_look_at_the_tunnel_is_made_in_a_ticked_hour_and_not_outside_one(js, monkeypatch):
    asked: list = []

    async def verify(session, owner, key="", max_age=0.0):
        asked.append(key)

    monkeypatch.setattr(missions, "verify_egress", verify)
    await _read()
    await save_settings(OWNER, run_hours={m: grid_of([]) for m in missions.EGRESS_GUARDED})
    async with db.session_factory()() as session:
        await missions.schedule_pass(session, OWNER, now=THREE)
        await session.commit()
    assert asked == [], "nothing the schedule reads is ticked: no look at the tunnel"
    await save_settings(OWNER, run_hours={"scout_boards": grid_of([3])})
    async with db.session_factory()() as session:
        await missions.schedule_pass(session, OWNER, now=THREE)
        await session.commit()
    assert asked == [""], "03:00 is ticked for the scout: the pass asks once"


# --- the pool ---------------------------------------------------------------------------------------------------------


def _ctx(settings_: Settings, now: datetime, *, running=(), room=True, paused=False) -> session_kinds._Ctx:
    return session_kinds._Ctx(OWNER, now, settings_, room, paused, set(), set(), set(running))


def _scope(key: str, ctx: session_kinds._Ctx):
    return session_kinds._scope(session_kinds.RUNGS[key], ctx, key)


@pytest.fixture
def _wired():
    session_kinds._wire()


def test_the_pool_hands_out_no_scheduled_rung_outside_the_ticked_hours_of_its_grid(_wired):
    s = Settings()
    assert _scope("search", _ctx(s, THREE)) == (True, None), "ticked, room: all of it"
    assert _scope("search", _ctx(s, NOON)) == (True, "owners"), "unticked: only what the owner started"
    assert _scope("search", _ctx(s, THREE, room=False)) == (True, "owners"), "no room in the budget: the same"
    assert _scope("browser", _ctx(s, NOON)) == (True, "owners") and _scope("map", _ctx(s, NOON)) == (True, "owners")
    only_three = _grids(analyse_finds=[3])  # the tagging, the prep and the packets keep to the analysis' grid
    assert _scope("tagging", _ctx(only_three, THREE)) == (True, "tagging")
    assert _scope("tagging", _ctx(only_three, NOON)) == (False, "tagging")


def test_the_rungs_that_run_on_need_wait_for_their_hours_too_unless_the_owner_started_the_kind(_wired):
    s = _grids(read_mail=[5], research_employers=[3], analyse_finds=[])
    assert _scope("mail", _ctx(s, THREE)) == (False, None), "the mail's hour is 5"
    assert _scope("mail", _ctx(s, THREE.replace(hour=5))) == (True, None)
    assert _scope("employer_research", _ctx(s, THREE)) == (True, None)
    assert _scope("analysis", _ctx(s, THREE)) == (False, None), "an empty grid: nothing of its own"
    assert _scope("analysis", _ctx(s, THREE, running=("researcher",))) == (True, None), "Run now takes it"
    assert _scope("your_packets", _ctx(s, THREE)) == (True, "owners"), "the owner's own rung never asks the grid"


def test_a_paused_schedule_closes_every_rung_of_the_schedule_but_not_the_owners_asks(_wired):
    s = Settings(**EVERY_HOUR)
    paused = _ctx(s, THREE, paused=True)
    assert _scope("search", paused) == (True, "owners") and _scope("analysis", paused) == (False, None)
    assert _scope("parse", paused) == (True, None), "a posting to split is the owner at the screen"
    assert _scope("analysis", _ctx(s, THREE, paused=True, running=("researcher",))) == (True, None)


async def test_a_pull_starts_no_step_whose_grid_is_not_ticked(js, monkeypatch):
    plans: list = []

    async def plan(reader, owner):
        plans.append(1)
        return pull._Plan("research")

    monkeypatch.setattr(pull, "_STEPS", (("research", "researcher", True, plan, None),))
    assert await pull._decide(None, OWNER, {f"{schedule_gate.STEP_PREFIX}research"}, True) is None
    assert plans == [], "the step is shut: its plan is not even made"
    assert await pull._decide(None, OWNER, set(), True) is not None


async def test_the_looks_of_the_pull_shut_the_steps_the_clock_and_a_pause_shut(js, monkeypatch):
    await save_settings(OWNER, run_hours={"research_employers": grid_of([]), "analyse_finds": grid_of(range(24))})
    monkeypatch.setattr(night, "in_ticked", ticked_except("research_employers"))
    async with db.session_factory()() as session:
        look = await session_kinds._look(session, OWNER)
    assert look is not None
    paused, _ = look
    assert f"{schedule_gate.STEP_PREFIX}employer" in paused and f"{schedule_gate.STEP_PREFIX}research" not in paused


async def test_the_pulls_rank_and_research_steps_are_shut_outside_the_analysis_grid(js, monkeypatch):
    """R-SCH-02: the rank and the role reads keep to the analysis grid; the employers' step keeps to its own."""
    await save_settings(OWNER, run_hours={"analyse_finds": grid_of([]), "research_employers": grid_of(range(24))})
    monkeypatch.setattr(night, "in_ticked", ticked_except("analyse_finds"))
    async with db.session_factory()() as session:
        look = await session_kinds._look(session, OWNER)
    assert look is not None
    paused, _ = look
    assert f"{schedule_gate.STEP_PREFIX}rank" in paused and f"{schedule_gate.STEP_PREFIX}research" in paused
    assert f"{schedule_gate.STEP_PREFIX}employer" not in paused


async def _the_pass_finishing_boards(monkeypatch, run_hours) -> list:
    """What `schedule_pass` asks of `finish_boards` at 03:00 with only these grids ticking anything."""
    from app.jobsearch.research import employer as employer_research

    called: list = []

    async def finish_boards(session, owner):
        called.append(owner)
        return 0

    async def no_look(session, owner, key="", max_age=0.0):
        return None

    monkeypatch.setattr(employer_research, "finish_boards", finish_boards)
    monkeypatch.setattr(missions, "verify_egress", no_look)
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await session.commit()
    await save_settings(OWNER, run_hours={**{m: grid_of([]) for m in default_run_hours()}, **run_hours})
    async with db.session_factory()() as session:
        await missions.schedule_pass(session, OWNER, now=THREE)
        await session.commit()
    return called


async def test_the_schedule_pass_finishes_no_taken_reports_boards_outside_the_research_grid(js, monkeypatch):
    """R-SCH-02: the board step of a taken report waits for a ticked hour of Research employers."""
    assert await _the_pass_finishing_boards(monkeypatch, {"research_employers": grid_of([])}) == []
    assert await _the_pass_finishing_boards(monkeypatch, {"research_employers": grid_of([3])}) == [OWNER]


# --- the rest of what the schedule reads ----------------------------------------------------------------------------


async def test_a_site_learning_project_starts_only_in_a_ticked_hour_of_the_searching_missions(js, monkeypatch):
    from app.sites import autostart, where

    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await where.add(session, OWNER, "https://board.example.test/jobs", read_by="app")
        await session.commit()
    monkeypatch.setattr(night, "in_ticked", ticked_except(*schedule_gate.SEARCHING))
    async with db.session_factory()() as session:
        assert await autostart.ensure_projects(session, OWNER, scheduled=True) == [], "outside the ticked hours"
        await schedule_gate.pause(session, OWNER)
        monkeypatch.setattr(night, "in_ticked", lambda s, mission, now=None: True)
        assert await autostart.ensure_projects(session, OWNER, scheduled=True) == [], "paused"
        await schedule_gate.resume(session, OWNER)
        assert len(await autostart.ensure_projects(session, OWNER, scheduled=True)) == 1, "ticked and running"
        await session.rollback()
    monkeypatch.setattr(night, "in_ticked", ticked_except(*schedule_gate.SEARCHING))
    async with db.session_factory()() as session:
        assert len(await autostart.ensure_projects(session, OWNER)) == 1, "the owner's own run, at any hour"


async def test_what_the_owner_adds_waits_for_a_ticked_hour_and_runs_at_once_when_he_started_the_pathfinder(
        js, monkeypatch):
    from app.jobsearch.pool import core as pool
    from app.jobsearch.work import engine_asks

    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await session.commit()
    monkeypatch.setattr(night, "in_ticked", ticked_except(*schedule_gate.SEARCHING))
    async with db.session_factory()() as session:
        assert await engine_asks.schedule_open(session, OWNER) is False
    monkeypatch.setattr(night, "in_ticked", lambda s, mission, now=None: True)
    async with db.session_factory()() as session:
        assert await engine_asks.schedule_open(session, OWNER) is True
        await schedule_gate.pause(session, OWNER)
        assert await engine_asks.schedule_open(session, OWNER) is False, "paused: it waits"
        await session.commit()

    async def running(session, owner, kind, now=None):
        return True

    monkeypatch.setattr(pool, "owner_running", running)
    async with db.session_factory()() as session:
        assert await engine_asks.schedule_open(session, OWNER) is True, "Run now on the pathfinder"


async def test_a_role_the_owner_added_with_no_text_waits_outside_the_ticked_hours(js, monkeypatch):
    from app.jobsearch.pipeline import from_posting
    from app.jobsearch.research import analysis

    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        role = Opportunity(owner=OWNER, slug="a", company="Firm a", title="Lead", match_key="firm a|lead",
                           status=stages.FIRST_IMPRESSION, origin="owner")
        session.add(role)
        await session.commit()
    calls: list = []

    async def wait_for_text(session, role, sentence="", detail=""):
        calls.append(sentence)

    async def start(session, owner, role, by_owner=False):
        calls.append("started")

    monkeypatch.setattr(analysis, "wait_for_text", wait_for_text)
    monkeypatch.setattr(analysis, "start", start)
    monkeypatch.setattr(from_posting.posting_text, "role_is_thin", lambda role: True)
    monkeypatch.setattr(night, "in_ticked", ticked_except(*schedule_gate.SEARCHING))
    async with db.session_factory()() as session:
        role = await session.scalar(select(Opportunity))
        assert await from_posting.start_added(session, OWNER, role) is False
    assert calls == ["Lead at Firm a is read in your next ticked hour."]
    monkeypatch.setattr(night, "in_ticked", lambda s, mission, now=None: True)
    async with db.session_factory()() as session:
        role = await session.scalar(select(Opportunity))
        assert await from_posting.start_added(session, OWNER, role) is True


async def test_the_mail_of_the_roles_go_opened_is_read_only_in_a_ticked_hour_of_the_mails_grid(js, monkeypatch):
    from app.jobsearch.browser import go_checks

    seen: list = []

    async def applied_by_mail(session, owner, now):
        seen.append(now)
        return 2

    monkeypatch.setattr(go_checks, "applied_by_mail", applied_by_mail)
    monkeypatch.setattr(schedule, "_opened_read", None)
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await session.commit()
    await _the_default_grids()
    assert await schedule.settle_opened(THREE) == 0 and seen == [], "03:00 is not an hour of the mail's grid"
    assert schedule._opened_read is None, "and no look was counted"
    assert await schedule.settle_opened(THREE.replace(hour=5)) == 2 and len(seen) == 1


async def test_go_is_pre_checked_once_in_the_first_ticked_hour_of_the_apply_tabs_grid(js, monkeypatch):
    from app.jobsearch.browser import go_checks

    made: list = []

    async def precheck(owner, now=None):
        made.append(owner)

    monkeypatch.setattr(go_checks, "precheck", precheck)
    monkeypatch.setattr(schedule, "_go_prechecked", {})
    await save_settings(OWNER, run_hours={"open_apply_tabs": grid_of([])})
    assert await schedule.start_go_precheck(OWNER, THREE.replace(hour=6)) is False, "an empty grid: no pre-check"
    await save_settings(OWNER, run_hours={"open_apply_tabs": grid_of([6, 7, 14])})
    assert await schedule.start_go_precheck(OWNER, THREE.replace(hour=5)) is False, "before the hour"
    assert await schedule.start_go_precheck(OWNER, THREE.replace(hour=14)) is False, "the 14:00 block is a later one"
    assert await schedule.start_go_precheck(OWNER, THREE.replace(hour=6, minute=20)) is True
    assert await schedule.start_go_precheck(OWNER, THREE.replace(hour=6, minute=40)) is False, "once a day"
    for task in list(schedule._go_checks_running):
        await task
    assert made == [OWNER]


async def test_the_pre_check_is_not_repeated_after_a_restart_in_the_first_hour(js, monkeypatch):
    """Deep review 2, item 43: the day was kept in memory only, so a restart in the first hour made the pre-check
    again. It is an engine fact now."""
    from app.jobsearch.browser import go_checks

    made: list = []

    async def precheck(owner, now=None):
        made.append(owner)

    monkeypatch.setattr(go_checks, "precheck", precheck)
    monkeypatch.setattr(schedule, "_go_prechecked", {})
    await save_settings(OWNER, run_hours={"open_apply_tabs": grid_of([6, 7])})
    assert await schedule.start_go_precheck(OWNER, THREE.replace(hour=6, minute=20)) is True
    for task in list(schedule._go_checks_running):
        await task
    monkeypatch.setattr(schedule, "_go_prechecked", {})  # the engine restarted: its memory is gone
    assert await schedule.start_go_precheck(OWNER, THREE.replace(hour=6, minute=40)) is False
    assert made == [OWNER]


async def test_the_mail_look_for_opened_roles_takes_no_writer_turn_outside_the_mails_hours(js, monkeypatch):
    """Deep review 2, item 44: the five-minute look read the profile and the gate on a writer's session."""
    monkeypatch.setattr(schedule, "_opened_read", None)
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await session.commit()
    await _the_default_grids()

    def refuse():
        raise AssertionError("a writer's session was taken to look at the clock")

    monkeypatch.setattr(db, "session_factory", refuse)
    assert await schedule.settle_opened(THREE) == 0


async def test_the_work_queues_description_reads_wait_for_a_ticked_hour(js, monkeypatch):
    from app.jobsearch.pool import core as pool

    read: list = []

    async def read_details(owner, limit, seconds):
        read.append(owner)
        return SimpleNamespace(filled=0, settled=0)

    monkeypatch.setattr(pool, "read_details", read_details)
    await save_settings(OWNER, run_hours={m: grid_of([]) for m in ("read_boards", "scout_boards", "read_browser",
                                                                    "research_employers")})
    run = SimpleNamespace(owner=OWNER, now=THREE)
    outcome = await handlers.role_details(run)
    assert read == [] and outcome.changed == 0, "nothing ticked: no page is read"
    await save_settings(OWNER, **EVERY_HOUR)
    await handlers.role_details(run)
    assert read == [OWNER]


# --- the catch-up and the route ---------------------------------------------------------------------------------------


async def test_the_catch_up_is_held_while_search_activity_is_paused_and_says_so(js):
    from app.jobsearch.missions import catch_up

    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await session.commit()
    await save_settings(OWNER, **EVERY_HOUR)
    async with db.session_factory()() as session:
        assert await catch_up._held(session, OWNER, THREE) is None
        await schedule_gate.pause(session, OWNER)
        assert await catch_up._held(session, OWNER, THREE) == {"why": catch_up.SEARCH_PAUSED, "until": None}
        assert catch_up.HOLD_WORDS[catch_up.SEARCH_PAUSED] == "search activity is paused"


async def test_the_pause_route_pauses_and_resumes_search_activity_and_the_missions_list_says_which(client):
    state = await client.get("/api/v1/missions/schedule-pause")
    assert state.json() == {"paused": False, "since": None}
    paused = (await client.post("/api/v1/missions/schedule-pause")).json()
    assert paused["paused"] is True and paused["since"]
    assert (await client.get("/api/v1/missions")).json()["schedule"]["paused"] is True
    assert (await client.post("/api/v1/missions/schedule-resume")).json() == {"paused": False, "since": None}
    assert (await client.get("/api/v1/missions")).json()["schedule"] == {"paused": False, "since": None}


async def test_a_paused_read_of_the_boards_is_cut_after_its_current_request_and_waits_for_the_next_block(js):
    """The audit of 2.44.0: `ReadBoards.stop` did nothing, so a paused read ran on. Now it sets the read's stop cell
    (`polite.READ_STOP`), every fetcher the read made reads out of time at once, and the read ends `block_cut`."""
    import uuid

    from app.jobsearch.fetch import polite
    from app.jobsearch.missions import boards_night
    from app.jobsearch.missions.kinds.read_boards import ReadBoards
    from app.jobsearch.models import MissionRun

    entry = MissionRun(id=uuid.uuid4())
    cell = boards_night._stops[entry.id] = [False]
    token = polite.READ_STOP.set(cell)
    try:
        fetch = polite.Fetcher()
        fetch.deadline = None
        assert not polite.timeup(fetch)
        assert await ReadBoards().stop(None, entry, "usage") is False, "no Claude, so no usage stop"
        assert await ReadBoards().stop(None, entry, "finish") is True
        assert polite.timeup(fetch), "paused: out of time at once"
    finally:
        polite.READ_STOP.reset(token)
        boards_night._stops.pop(entry.id, None)
    assert await ReadBoards().stop(None, entry, "finish") is False, "no read in flight"


async def test_ticking_the_first_cell_of_the_apply_tabs_grid_turns_the_paused_mission_on(js):
    """The audit of 2.44.0: nothing turned the mission on when its grid (empty to start) was ticked, so the 6:30 tabs
    never started (PRD 25.10)."""
    async with db.session_factory()() as session:
        await missions.ensure(session, OWNER)
        tabs = await session.scalar(select(Mission).where(Mission.key == "open_apply_tabs"))
        tabs.state = "paused"  # as an install that had it paused before the grids has it
        await session.commit()

    async def state() -> str:
        async with db.session_factory()() as session:
            return (await session.scalar(select(Mission).where(Mission.key == "open_apply_tabs"))).state

    assert await state() == "paused"
    await save_settings(OWNER, active_sessions=3)
    assert await state() == "paused", "a save that ticks nothing of its grid changes nothing"
    await save_settings(OWNER, run_hours={**default_run_hours(), "open_apply_tabs": grid_of([6])})
    assert await state() == "on"


async def test_pausing_search_activity_asks_the_engine_for_one_schedule_pass_and_never_fails_without_it(
        client, monkeypatch):
    """The audit of 2.48.0: a running scheduled run was stopped only at the next five-minute look. The route asks the
    engine for one look at the clock (`mission.schedule_pass`, PRD 25.14); no answer is needed."""
    from app.jobsearch.missions import routes

    asked: list = []

    async def ask(session, owner, name, args, wait_s):
        asked.append((name, args))
        return None  # the engine is stopped: the ask is kept, the page shows no error

    monkeypatch.setattr(routes.engine_calls, "ask", ask)
    paused = await client.post("/api/v1/missions/schedule-pause")
    assert paused.status_code == 200 and paused.json()["paused"] is True
    assert asked == [("mission.schedule_pass", {})]
    await client.post("/api/v1/missions/schedule-resume")
    assert asked == [("mission.schedule_pass", {})] * 2, (
        "resuming asks a look too (2.58.1, the owner, 2026-12-07): "
        "a Resume in a block's last minutes starts what is due"
    )


async def test_the_engines_schedule_pass_ask_stops_a_scheduled_run_in_flight_after_a_pause(js, monkeypatch):
    from app.jobsearch.missions import asked

    stopped: list = []

    async def pass_(session, owner, now=None):
        stopped.append(owner)
        return []

    monkeypatch.setattr(missions, "schedule_pass", pass_)
    async with db.session_factory()() as session:
        assert await asked.schedule_pass(session, OWNER, {}) == {}
    assert stopped == [OWNER]


async def test_pausing_search_activity_leaves_the_page_browser_open(js, monkeypatch):
    """R-SCH-08: a pause stops scheduled work after its item; the page browser stays open (no close, no driver stop)."""
    from app.jobsearch.browser import camoufox
    from app.jobsearch.missions import boards_night

    calls: list = []

    class Driver:
        async def stop(self, why="stopped"):
            calls.append("driver.stop")

    class Browser:
        driver = Driver()
        users = 0

        async def close(self, only_idle=False):
            calls.append("close")

    fake = Browser()
    monkeypatch.setattr(camoufox, "_shared", fake)
    monkeypatch.setattr(boards_night, "start_in_background", lambda *a: None)
    read = await _read()
    await save_settings(OWNER, **EVERY_HOUR)
    async with db.session_factory()() as session:
        mission = await session.get(Mission, read.id)
        run = await missions.start(session, OWNER, mission, "schedule", now=THREE)
        assert run is not None and run.outcome == "running"
        kind = missions.kind_of(missions.READ)

        async def settle(session, entry):
            return None

        async def stop(session, entry, why, note=""):
            calls.append(f"stop {why}")
            return True

        monkeypatch.setattr(kind, "settle", settle)
        monkeypatch.setattr(kind, "stop", stop)
        await schedule_gate.pause(session, OWNER, THREE)
        await missions.schedule_pass(session, OWNER, now=THREE + timedelta(minutes=5))
        await session.commit()
    assert "stop finish" in calls, "the run in flight was stopped after its item"
    assert camoufox.shared() is fake and fake.driver is not None
    assert "close" not in calls and "driver.stop" not in calls
