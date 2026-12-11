"""The browser queue's deep review, the pool and the budget (findings 10 to 13 and 40 to 43): what holds a browser
session, whose start lifts which grid, whose ask a session was, what the budget guesses the running sessions cost, the
page's counts after Run now, the end-of-day lines and the held kinds of the researcher group. Every name is made up."""

import json
from datetime import UTC, datetime, timedelta

from app import db, egress
from app.agents import roster
from app.jobsearch import facts
from app.jobsearch.fetch import light_check
from app.jobsearch.missions import core as missions
from app.jobsearch.pool import budget
from app.jobsearch.pool import core as pool
from app.jobsearch.profile import store as profile_store
from app.jobsearch.profile.schema import NETWORK_MISSIONS, grid_of
from app.jobsearch.work import schedule_gate as gate
from app.jobsearch.work import session_kinds
from app.models.agent import AgentRunner
from app.timeutil import owner_zone
from tests.builders import analysis_setup
from tests.support import OWNER, committed, pin_clock, save_settings

ZONE = "America/New_York"
NOW = datetime(2027, 6, 15, 16, 0, tzinfo=UTC)  # noon in ZONE: outside the 1 to 7 AM grids


def _at(hour: int, minute: int = 0, day: int = 15) -> datetime:
    """An instant that is this local time in `ZONE` on a June day of 2027 (UTC-4)."""
    return datetime(2027, 6, day, hour, minute, tzinfo=UTC) + timedelta(hours=4)


def _local(hour: int, minute: int = 0) -> datetime:
    """A moment on a made-up day in the owner's own zone, whatever it is (the budget's day is the owner's)."""
    return datetime(2026, 10, 19, hour, minute, tzinfo=owner_zone())


async def _read(call, *args, **kwargs):
    async with db.read_session_factory()() as reader:
        return await call(reader, *args, **kwargs)


# --- 10: a browser session is not started while the tunnel is wanted and unfit --------------------------------------


async def test_the_pool_starts_no_browser_session_while_a_wanted_vpn_is_not_up(js, monkeypatch):
    monkeypatch.setattr(light_check, "on", False)
    monkeypatch.setattr(egress.settings, "egress_wanted", True)
    monkeypatch.setattr(egress.settings, "egress_proxy", "")
    assert egress.down()
    held = lambda at=NOW: _read(pool.automatic_browser_held, OWNER, pool.BROWSER_READER, at)  # noqa: E731
    assert await held() is True, "wanted and not up: a session would be told to stop at once"
    await committed(pool.ask_browser, OWNER, pool.BROWSER_READER, NOW)
    assert await held() is False, "the owner's Run now still starts one"


async def test_the_pool_starts_no_browser_session_while_the_last_check_found_the_wrong_exit(js, monkeypatch):
    await save_settings(OWNER, wireguard_config="C:/vpn/example.conf", search_from="DE")
    monkeypatch.setattr(light_check, "on", False)
    monkeypatch.setattr(egress.settings, "egress_wanted", False)
    now = 1000.0
    monkeypatch.setattr(egress, "clock", lambda: now)
    held = lambda: _read(pool.automatic_browser_held, OWNER, pool.BROWSER_READER, NOW)  # noqa: E731
    wrong = egress.Verdict(now, "C:/vpn/example.conf", "DE", "The reads leave from FR, not DE, so nothing was read.")
    monkeypatch.setattr(egress, "_verdict", wrong)
    assert await held() is True
    monkeypatch.setattr(egress, "_verdict", egress.Verdict(now, "C:/vpn/example.conf", "DE", None))
    assert await held() is False, "a good check holds nothing"
    monkeypatch.setattr(egress, "_verdict", egress.Verdict(now - egress.FRESH_SECONDS - 1, "C:/vpn/example.conf",
                                                           "DE", wrong.reason))
    assert await held() is False, "an old failure holds nothing: the session's first call checks again"
    monkeypatch.setattr(egress, "_verdict", None)
    assert await held() is False, "no check made yet: the session's first call makes it"


# --- 11: Run now on one mission of a shared group lifts that mission's grid alone -----------------------------------


async def _ctx(at: datetime = NOW) -> session_kinds._Ctx:
    async with db.session_factory()() as session:
        settings = (await profile_store.current(session, OWNER)).settings
        return await session_kinds._ctx(session, OWNER, settings, at)


async def test_run_now_on_the_mail_lifts_the_mails_grid_and_not_the_analysis_or_the_employer_research(js, monkeypatch):
    pin_clock(monkeypatch, NOW, ZONE)
    await analysis_setup()
    await save_settings(OWNER, run_hours={m: grid_of(range(1, 7)) for m in ("read_mail", "analyse_finds",
                                                                              "research_employers")})
    await committed(pool.owner_started_mission, OWNER, missions.READ_MAIL, NOW)
    ctx = await _ctx()
    group = session_kinds.RESEARCHER
    assert ctx.owner_running(group), "the group is the owner's for the kinds that read it as before"
    assert ctx.started_for(group, gate.RUNG_GRIDS["mail"]) is True
    assert ctx.started_for(group, gate.RUNG_GRIDS["analysis"]) is False
    assert ctx.started_for(group, gate.RUNG_GRIDS["coach"]) is False
    assert ctx.started_for(group, gate.RUNG_GRIDS["employer_research"]) is False
    assert ctx.started_for(group, gate.STEP_GRIDS["employer"]) is False
    assert session_kinds._scope(session_kinds.RUNGS["mail"], ctx, "mail")[0] is True
    assert session_kinds._scope(session_kinds.RUNGS["analysis"], ctx, "analysis") == (False, None)
    assert session_kinds._scope(session_kinds.RUNGS["employer_research"], ctx, "employer_research") == (False, None)


async def test_run_now_on_the_kind_itself_or_a_start_no_mission_wrote_lifts_the_whole_group(js, monkeypatch):
    pin_clock(monkeypatch, NOW, ZONE)
    await analysis_setup()
    await committed(pool.owner_started_mission, OWNER, missions.READ_MAIL, NOW)
    await committed(facts.put, OWNER, pool.OWNER_KIND + session_kinds.RESEARCHER, NOW.isoformat())
    ctx = await _ctx()
    assert ctx.started_for(session_kinds.RESEARCHER, gate.RUNG_GRIDS["analysis"]) is True
    await committed(facts.drop, OWNER, pool.OWNER_KIND + session_kinds.RESEARCHER)
    await committed(facts.drop, OWNER, pool.OWNER_MISSION + missions.READ_MAIL)
    ctx = await _ctx()
    assert ctx.started_for(session_kinds.RESEARCHER, gate.RUNG_GRIDS["analysis"]) is True, "a raw group start is whole"


async def test_run_now_on_a_kind_writes_the_kind_start_the_page_runs_the_group_by(js, monkeypatch):
    pin_clock(monkeypatch, NOW, ZONE)
    await analysis_setup()
    await committed(pool.run_kind, OWNER, session_kinds.RESEARCHER)
    assert (await _ctx()).kind_asks == {session_kinds.RESEARCHER}


# --- 12: a session that began before the owner's ask is not the owner's ---------------------------------------------


async def test_an_ask_made_after_a_session_began_is_not_that_sessions_ask(js):
    await committed(pool.owner_started_mission, OWNER, missions.ANALYSE, NOW)
    run = lambda at: _read(pool.owner_running, OWNER, pool.RESEARCHER, at)  # noqa: E731
    assert await run(NOW - timedelta(minutes=5)) is False, "the session began five minutes before the ask"
    assert await run(NOW) is True
    assert await run(NOW + timedelta(minutes=59)) is True
    assert await run(NOW + pool.ASK_STANDS) is False
    assert await _read(pool.owners_running, OWNER, NOW - timedelta(seconds=1)) == set()
    assert await _read(pool.owners_running, OWNER, NOW) == {pool.RESEARCHER}


async def test_a_session_that_began_before_run_now_is_counted_against_the_budget(js):
    await save_settings(OWNER, run_hours={m: grid_of(range(1, 7)) for m in NETWORK_MISSIONS})
    began, ended = _local(3, 0), _local(3, 30)
    await committed(pool.owner_started_mission, OWNER, missions.ANALYSE, _local(3, 10))
    budget.note_start(OWNER, "analyst-early", began)
    async with db.session_factory()() as session:
        row = await budget.record(session, OWNER, "analyst-early", "analyst", {"cost_usd": 1.5}, ended)
        await session.commit()
    assert row is not None and row.background is True
    async with db.session_factory()() as session:
        late = await budget.record(session, OWNER, "analyst-late", "analyst", {"cost_usd": 1.5}, _local(3, 40))
    assert late is not None and late.background is False, "one that began after the ask is the owner's"


# --- 13: the running guess counts the pull's sessions only ----------------------------------------------------------


async def test_the_budget_guess_for_running_sessions_leaves_out_the_owners_sessions(js):
    await save_settings(OWNER, run_hours={m: grid_of(range(1, 7)) for m in NETWORK_MISSIONS})
    now = _local(3, 0)
    async with db.session_factory()() as session:
        await budget.record(session, OWNER, "analyst-done", "analyst", {"cost_usd": 1.0}, now)
        for n, kind in enumerate((roster.ANALYST, roster.WRITER, roster.WRITER), 1):
            session.add(AgentRunner(owner=OWNER, name=f"session-{n}", kind=kind, state="working",
                                    session_id=f"{kind}-{n}", since=now, seen_at=now))
        await session.commit()
    async with db.session_factory()() as session:
        st = await budget.state(session, OWNER, now)
    assert st.running == 3.0 * 1.0, "three working: two writers and an analyst, all the pull's"
    await committed(pool.owner_started_mission, OWNER, missions.GO, now)  # Launch: the writers are the owner's
    async with db.session_factory()() as session:
        st = await budget.state(session, OWNER, now)
    assert st.running == 1.0, "only the analyst is the pull's running work"
    assert not st.reached or st.budget is not None


async def test_nothing_is_guessed_as_running_outside_the_ticked_hours(js):
    await save_settings(OWNER, run_hours={m: grid_of(range(1, 7)) for m in NETWORK_MISSIONS})
    async with db.session_factory()() as session:
        await budget.record(session, OWNER, "analyst-done", "analyst", {"cost_usd": 1.0}, _local(3, 0))
        session.add(AgentRunner(owner=OWNER, name="session-1", kind=roster.ANALYST, state="working",
                                session_id="analyst-1", since=_local(9, 0), seen_at=_local(9, 0)))
        await session.commit()
        assert (await budget.state(session, OWNER, _local(9, 0))).running == 0.0


# --- 41: Run now starts the page's counts afresh, whichever program wrote it ----------------------------------------


async def test_the_pages_kept_counts_are_worked_out_again_once_the_owner_asked_for_work(js, monkeypatch):
    monkeypatch.setattr(pool, "COUNTS_FOR", timedelta(seconds=30))
    pool._counts.clear()
    made: list[int] = []

    async def counts(session, owner):
        made.append(1)
        return {"researcher": len(made)}

    monkeypatch.setattr(pool, "waiting_counts", counts)
    async with db.read_session_factory()() as reader:
        assert await pool._page_counts(reader, OWNER) == {"researcher": 1}
        assert await pool._page_counts(reader, OWNER) == {"researcher": 1}, "kept while nothing was asked"
    later = datetime.now(UTC) + timedelta(seconds=5)
    await committed(facts.put, OWNER, pool.OWNER_ASKED + pool.RESEARCHER, later.isoformat())  # the engine's Run now
    async with db.read_session_factory()() as reader:
        assert await pool._page_counts(reader, OWNER) == {"researcher": 2}, "the ask is newer than the kept counts"
    pool._counts.clear()


async def test_run_kind_clears_nothing_in_the_engines_memory_of_the_page(js):
    assert isinstance(pool._counts, dict)
    pool._counts[OWNER] = (0.0, datetime.now(UTC), {})
    await committed(pool.run_kind, OWNER, pool.WRITER)
    assert OWNER in pool._counts, "the cache is the page's: the ask's row is what tells it"
    pool._counts.clear()


# --- 42: the end-of-day lines ---------------------------------------------------------------------------------------


async def test_a_write_that_fails_leaves_the_day_to_be_taken_again(js, monkeypatch):
    pin_clock(monkeypatch, _at(7, 0), ZONE)
    await analysis_setup()
    await save_settings(OWNER, run_hours={m: grid_of(range(1, 7)) for m in NETWORK_MISSIONS})
    async with db.session_factory()() as session:
        assert not await pool.note_window(session, OWNER, _at(6, 55))
        assert await pool.note_window(session, OWNER, _at(7, 0))
        await session.rollback()  # the loop's commit failed
    async with db.session_factory()() as session:
        assert await pool.note_window(session, OWNER, _at(7, 5)), "the memory was not set before the commit"
        await session.commit()
    async with db.session_factory()() as session:
        assert not await pool.note_window(session, OWNER, _at(7, 10)), "committed: once for the day"
        assert json.loads(await facts.get(session, OWNER, "night_spend"))["day"] == "2027-06-15"


async def test_a_restart_after_the_days_last_block_with_yesterdays_lines_kept_takes_todays(js, monkeypatch):
    pin_clock(monkeypatch, _at(10, 0), ZONE)
    await analysis_setup()
    await save_settings(OWNER, run_hours={m: grid_of(range(1, 7)) for m in NETWORK_MISSIONS})
    await committed(facts.put, OWNER, "night_spend", json.dumps({"day": "2027-06-14", "line": "yesterday"}))
    pool._in_window.clear()
    async with db.session_factory()() as session:
        assert await pool.note_window(session, OWNER, _at(10, 0)), "today's last block ended: today's lines are due"
        await session.commit()
    async with db.session_factory()() as session:
        assert json.loads(await facts.get(session, OWNER, "night_spend"))["day"] == "2027-06-15"
        left = json.loads(await facts.get(session, OWNER, "night_left"))
    assert left["day"] == "2027-06-15"
    pool._in_window.clear()
    async with db.session_factory()() as session:
        assert not await pool.note_window(session, OWNER, _at(10, 5)), "taken: nothing again after another restart"


# --- 43: a held kind of the researcher group stops its own step ------------------------------------------------------


def test_a_held_mail_or_coach_stops_no_step_of_the_pull_and_a_held_analysis_only_its_own():
    assert session_kinds._held_skips(session_kinds.MAIL) == set()
    assert session_kinds._held_skips(session_kinds.COACH) == set()
    assert session_kinds._held_skips(session_kinds.ANALYSIS) == {f"{gate.STEP_PREFIX}research"}
    assert session_kinds._held_skips(session_kinds.RESEARCHER) == {f"{gate.STEP_PREFIX}employer"}
    assert session_kinds._held_skips(session_kinds.BROWSER_READER) == {session_kinds.BROWSER_READER}
    assert session_kinds._held_skips(session_kinds.PARSER) == set(), "an owner's ask has no group"


async def test_a_held_mail_leaves_the_pulls_research_and_employer_steps_to_start(js, monkeypatch):
    pin_clock(monkeypatch, _at(3, 0), ZONE)
    await analysis_setup()
    await save_settings(OWNER, run_hours={m: grid_of(range(1, 7)) for m in NETWORK_MISSIONS})
    session_kinds.forget_holds() if hasattr(session_kinds, "forget_holds") else session_kinds._held.clear()
    session_kinds._held[(OWNER, session_kinds.MAIL)] = (_at(3, 0), None)

    async def same(session, owner, name):
        return None

    monkeypatch.setattr(session_kinds, "_signature", same)
    async with db.session_factory()() as session:
        skip = await session_kinds._look(session, OWNER)
    session_kinds._held.clear()
    assert skip is not None
    names, _spare = skip
    assert session_kinds.RESEARCHER not in names and f"{gate.STEP_PREFIX}research" not in names
    assert f"{gate.STEP_PREFIX}employer" not in names
