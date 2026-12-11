"""Figure `silent` (docs/PRD.md path 50.5; the owner, 2026-12-03): the housekeeping and background tasks that fix or
drop things without saying so add what they fixed to the day's tally under `silent:<kind>`, and night.summary says the
day's count by kind (door only). A part that fixes nothing adds nothing, and the count never raises into the part.
Fakes only: the test database, no network, no sleeps (the retry's delay is zero), made-up names."""

from datetime import UTC, datetime, timedelta

import pytest

from app import db
from app import settings as app_settings
from app.agents import roster
from app.jobsearch.browser import leases as browser_leases
from app.jobsearch.browser.recipes import live as recipe_live
from app.jobsearch.figures import silent
from app.jobsearch.missions import search_run
from app.jobsearch.models import HandOut
from app.jobsearch.postings import sourced
from app.jobsearch.work import day_tally, hand_outs, hours, housekeeping, stuck
from app.sites import escalation, wake_ops
from tests.sites.builders import new_project, take
from tests.support import OWNER

NOW = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _fresh(js):
    day_tally.reset()
    yield
    day_tally.reset()


async def _sums() -> dict:
    async with db.session_factory()() as session:
        got = await day_tally.read(session, OWNER, hours.day_of())
    return {k: v for k, v in got["sums"].items() if k.startswith(silent.PREFIX)}


def test_a_note_adds_to_the_days_tally_and_nothing_for_nothing():
    silent.note("claims_lapsed", 3)
    silent.note("claims_lapsed", 0)
    silent.note("board_sweeps", -1)
    assert day_tally._sums[hours.day_of()] == {"silent:claims_lapsed": 3}


def test_a_note_never_raises_into_the_part(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("the tally is broken")

    monkeypatch.setattr(day_tally, "add", boom)
    silent.note("claims_lapsed", 1)  # no exception


# --- the sweep, the claims, the leases and the search the housekeeping pass fixes -----------------------------------


async def test_the_sweep_counts_the_stuck_runs_it_closed_and_none_when_it_closed_none():
    closing: list[object] = []

    async def find(cutoff):
        return list(closing)

    async def close(row):
        return None

    async with db.session_factory()() as session:
        await stuck.settle_stuck(session, OWNER, now=NOW, since=None, what="a run", find=find, close=close)
    assert await _sums() == {}
    closing.extend(["a", "b"])
    async with db.session_factory()() as session:
        await stuck.settle_stuck(session, OWNER, now=NOW, since=None, what="a run", find=find, close=close)
    assert await _sums() == {"silent:stuck_runs_closed": 2}


async def test_lapsed_claims_removed_are_counted():
    async with db.session_factory()() as session:
        assert await hand_outs.expire(session, OWNER, NOW) == 0
    assert await _sums() == {}
    async with db.session_factory()() as session:
        session.add(HandOut(owner=OWNER, kind="parser", items=[], lease_until=NOW - timedelta(hours=3),
                            created_at=NOW - timedelta(hours=3)))
        await session.flush()
        assert await hand_outs.expire(session, OWNER, NOW) == 1
    assert await _sums() == {"silent:claims_lapsed": 1}


async def test_a_day_of_taken_claims_tidied_is_no_lapse(monkeypatch):
    """A taken claim is removed a day after it was taken as a matter of course: it is not a lapse (PRD 50.5a)."""
    async with db.session_factory()() as session:
        for n in range(3):
            session.add(HandOut(owner=OWNER, kind="parser", items=[], session_id=f"s{n}",
                                created_at=NOW - timedelta(days=2), lease_until=NOW - timedelta(days=2),
                                taken_at=NOW - timedelta(days=2)))
        await session.flush()
        assert await hand_outs.expire(session, OWNER, NOW) == 3, "the rows are still tidied"
    assert await _sums() == {}


async def test_only_the_untaken_claims_that_lapsed_are_counted_beside_the_taken_ones_tidied():
    async with db.session_factory()() as session:
        session.add(HandOut(owner=OWNER, kind="parser", items=[], lease_until=NOW - timedelta(hours=3),
                            created_at=NOW - timedelta(hours=3)))
        session.add(HandOut(owner=OWNER, kind="parser", items=[], session_id="s", taken_at=NOW - timedelta(days=2),
                            created_at=NOW - timedelta(days=2), lease_until=NOW - timedelta(days=2)))
        await session.flush()
        assert await hand_outs.expire(session, OWNER, NOW) == 2
    assert await _sums() == {"silent:claims_lapsed": 1}


@pytest.mark.parametrize("debug", [True, False])
async def test_a_claim_for_an_item_another_live_claim_names_is_logged_in_debug_mode_only(monkeypatch, caplog, debug):
    monkeypatch.setattr(app_settings.settings, "debug", debug)
    async with db.session_factory()() as session:
        first = await hand_outs.claim(session, OWNER, "browser_reader", ["i1", "i2"], "runner-1", NOW)
        with caplog.at_level("INFO", logger="app.night.claims"):
            second = await hand_outs.claim(session, OWNER, "browser_reader", ["i2", "i3"], "runner-2",
                                           NOW + timedelta(seconds=4))
    assert first is not None and second is not None, "the claim is made either way: the protocol is unchanged"
    lines = [r.getMessage() for r in caplog.records if r.name == "app.night.claims"]
    if not debug:
        assert lines == []
        return
    (line,) = lines
    assert line.startswith("double") and f"other={first.id}" in line and "other_runner=runner-1" in line
    assert "runner=runner-2" in line and "items=i2" in line and "other_state=live" in line, line


async def test_leases_that_ran_out_are_counted_by_the_minute_tick_and_the_whole_pass(monkeypatch):
    async def expire(session, owner, now):
        return 2

    async def owed(session, owner, now):
        return True  # a lease ran out: the look on a reader finds one

    monkeypatch.setattr(browser_leases, "owed", owed)
    monkeypatch.setattr(browser_leases, "expire", expire)
    async with db.session_factory()() as session:
        await housekeeping.settle(session, OWNER, ("leases",))
    assert await _sums() == {"silent:leases_expired": 2}
    async with db.session_factory()() as session:
        did = await housekeeping.settle(session, OWNER, ("browser",))
    assert did == {"browser": 1}, "the pass's own answer is as it was"
    assert await _sums() == {"silent:leases_expired": 4}


async def test_no_lease_run_out_adds_nothing(monkeypatch):
    async def expire(session, owner, now):
        return 0

    monkeypatch.setattr(browser_leases, "expire", expire)
    async with db.session_factory()() as session:
        await housekeeping.settle(session, OWNER, ("leases",))
    assert await _sums() == {}


@pytest.mark.parametrize(("stale", "counted"), [(True, {"silent:searches_resumed": 1}), (False, {})])
async def test_an_orphaned_search_taken_up_again_is_counted_and_a_live_one_is_not(monkeypatch, stale, counted):
    async def open_run(session, owner):
        return object()

    async def clocks(session, owner):
        return type("Clocks", (), {"stuck": timedelta(minutes=5)})()

    monkeypatch.setattr(search_run, "open_run", open_run)
    monkeypatch.setattr(roster, "clocks", clocks)
    monkeypatch.setattr(roster, "resume_if_stale", lambda run, after: stale)
    async with db.session_factory()() as session:
        await housekeeping.settle(session, OWNER, ("search_steps",))
    assert await _sums() == counted


# --- the background tasks that log only warnings ---------------------------------------------------------------------


async def test_a_board_sweep_counts_the_roles_it_sourced_and_a_failed_one_nothing(monkeypatch):
    async def sweep(owner):
        return 3

    monkeypatch.setattr(sourced, "sweep_boards", sweep)
    assert await sourced._sweep_boards_safely(OWNER) == 3
    assert await _sums() == {"silent:board_sweeps": 3}

    async def fail(owner):
        raise RuntimeError("down")

    monkeypatch.setattr(sourced, "sweep_boards", fail)
    assert await sourced._sweep_boards_safely(OWNER) == 0
    assert await _sums() == {"silent:board_sweeps": 3}


async def test_an_own_board_lookup_counts_the_roles_it_sourced(monkeypatch):
    async def open_now(owner, now=None):
        return True

    async def lookup(owner):
        return 2

    monkeypatch.setattr(sourced, "own_lookup_open", open_now)
    monkeypatch.setattr(sourced, "lookup_own_boards", lookup)
    assert await sourced._own_board_lookup_safely(OWNER) == 2
    assert await _sums() == {"silent:own_lookups": 2}


async def test_a_wake_retry_that_knocked_is_counted_and_one_nobody_waits_for_is_not(monkeypatch):
    monkeypatch.setattr(wake_ops, "RETRY_DELAYS", (0,))
    waiting = {"yes": False}

    async def work_waiting(project_id, since):
        return waiting["yes"]

    async def knock(project_id):
        return True

    monkeypatch.setattr(wake_ops, "work_waiting", work_waiting)
    monkeypatch.setattr(wake_ops, "_knock", knock)
    await wake_ops._retry("p1", NOW)
    assert await _sums() == {}
    waiting["yes"] = True
    await wake_ops._retry("p1", NOW)
    assert await _sums() == {"silent:wake_retries": 1}


async def test_a_planner_run_tried_again_is_counted_and_a_pass_with_none_adds_nothing():
    async with db.session_factory()() as session:
        assert await escalation.retry_planner_runs(session) == []
    assert await _sums() == {}
    async with db.session_factory()() as session:
        project = await new_project(session, owner_added=True)
        conn = await roster.ensure_roster(session, OWNER)
        planning = await take(session, project, conn)
        planning.checked_out_at = datetime.now(UTC) - timedelta(hours=2)
        await session.flush()
        assert len(await escalation.retry_planner_runs(session)) == 1
    assert await _sums() == {"silent:planner_retries": 1}


@pytest.mark.parametrize(("answer", "counted"), [("ok", {"silent:first_reads": 1}), ("none", {"silent:first_reads": 1}),
                                                 ("skipped", {}), ("error", {})])
async def test_a_first_read_of_a_kept_recipe_is_counted_when_it_looked_at_the_site(monkeypatch, answer, counted):
    async def first_read(owner, site_id):
        return answer

    monkeypatch.setattr(recipe_live, "first_read", first_read)
    await recipe_live._first_read_safely(OWNER, "site")
    assert await _sums() == counted


# --- the figure ------------------------------------------------------------------------------------------------------


async def test_the_figure_says_the_days_count_by_kind_and_nothing_on_a_quiet_day():
    day = hours.day_of()
    async with db.session_factory()() as session:
        assert await silent.section(session, OWNER, day, NOW, NOW) is None
    silent.note("claims_lapsed", 2)
    silent.note("board_sweeps", 1)
    async with db.session_factory()() as session:
        got = await silent.section(session, OWNER, day, NOW, NOW)
    assert got is not None and got.door == {"by_kind": {"claims_lapsed": 2, "board_sweeps": 1}, "total": 3}
    async with db.session_factory()() as session:
        assert await silent.section(session, OWNER, day - timedelta(days=1), NOW, NOW) is None


