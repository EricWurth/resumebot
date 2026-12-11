"""What a mission run did, as numbers (docs/PRD.md 25.10): how long, how many items, page loads, dollars, and whether
it was idle, kept once at the run's close and worked out on read for a run closed before. Fakes only: the test database
and fixed times."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app import db
from app.jobsearch.missions import core as missions
from app.jobsearch.missions import run_counts
from app.jobsearch.models import AgentSpend, BrowserAttempt, BrowserItem, Mission, MissionRun
from tests.support import OWNER

BEGAN = datetime(2026, 12, 2, 6, 0, tzinfo=UTC)
ENDED = BEGAN + timedelta(minutes=45)
SID = "worker-1a2b"


async def _run(session, key, started, outcome="done", ended=ENDED):
    await missions.ensure(session, OWNER)
    mission = (await session.scalars(select(Mission).where(Mission.owner == OWNER, Mission.key == key))).one()
    entry = MissionRun(owner=OWNER, mission_id=mission.id, started_by="schedule", started_at=BEGAN, ended_at=ended,
                       outcome=outcome, summary="x", started=started)
    session.add(entry)
    await session.flush()
    return entry


async def _attempts(session, n, session_id=SID, outcome="found"):
    item = BrowserItem(owner=OWNER, kind="source", target=f"https://example.test/{session_id}-{outcome}",
                       domain="example.test", next_at=BEGAN)
    session.add(item)
    await session.flush()
    for _ in range(n):
        session.add(BrowserAttempt(owner=OWNER, item_id=item.id, kind="source", at=BEGAN + timedelta(minutes=5),
                                   outcome=outcome, session_id=session_id))


def _items(n):
    return [{"kind": "source", "result": "found"} for _ in range(n)]


async def test_a_closed_browser_run_counts_its_items_page_loads_and_dollars(js):
    async with db.session_factory()() as session:
        entry = await _run(session, missions.BROWSER, {"session_id": SID, "items": _items(3)})
        await _attempts(session, 2)
        await _attempts(session, 1, outcome="no_result")  # a lease that ran out loaded nothing
        await _attempts(session, 4, session_id="worker-other")
        session.add(AgentSpend(owner=OWNER, session_id=SID, kind="browser_reader", cost_usd=1.25, at=ENDED))
        session.add(AgentSpend(owner=OWNER, session_id="worker-other", kind="browser_reader", cost_usd=9.0, at=ENDED))
        await session.flush()
        counts = await run_counts.counts_of(session, entry, missions.BROWSER)
    assert counts == {"seconds": 2700, "items": 3, "page_loads": 2, "usd": 1.25, "idle": False}


async def test_a_browser_run_that_handed_back_nothing_is_idle(js):
    async with db.session_factory()() as session:
        entry = await _run(session, missions.BROWSER, {"session_id": SID, "items": []})
        counts = await run_counts.counts_of(session, entry, missions.BROWSER)
    assert counts["items"] == 0 and counts["page_loads"] == 0 and counts["idle"] is True


async def test_a_failed_run_keeps_its_seconds_and_is_never_idle(js):
    async with db.session_factory()() as session:
        entry = await _run(session, missions.BROWSER, {"session_id": SID, "items": []}, outcome="failed")
        counts = await run_counts.counts_of(session, entry, missions.BROWSER)
    assert counts["seconds"] == 2700 and counts["idle"] is False


async def test_seconds_is_none_while_the_run_is_going(js):
    async with db.session_factory()() as session:
        entry = await _run(session, missions.BROWSER, {"session_id": SID, "items": []}, outcome="running", ended=None)
        counts = await run_counts.counts_of(session, entry, missions.BROWSER)
    assert counts["seconds"] is None and counts["idle"] is False


async def test_a_run_of_a_kind_with_no_session_takes_its_kinds_spend_inside_its_window(js):
    async with db.session_factory()() as session:
        entry = await _run(session, missions.RESEARCH, {"done": 4})
        session.add(AgentSpend(owner=OWNER, session_id="researcher-1", kind="researcher", cost_usd=2.0,
                               at=BEGAN + timedelta(minutes=10)))
        session.add(AgentSpend(owner=OWNER, session_id="researcher-2", kind="researcher", cost_usd=5.0,
                               at=ENDED + timedelta(hours=1)))
        session.add(AgentSpend(owner=OWNER, session_id="search-1", kind="search", cost_usd=7.0,
                               at=BEGAN + timedelta(minutes=10)))
        await session.flush()
        counts = await run_counts.counts_of(session, entry, missions.RESEARCH)
    assert counts["items"] == 4 and counts["usd"] == 2.0 and counts["page_loads"] is None


async def test_the_read_counts_boards_seen_and_the_feed_requests_as_page_loads_and_no_dollars(js):
    async with db.session_factory()() as session:
        entry = await _run(session, missions.READ, {"seen": 120, "board_feed": {"requests": 30}})
        await _attempts(session, 2, session_id="code-1")
        await session.flush()
        counts = await run_counts.counts_of(session, entry, missions.READ)
    assert counts["items"] == 120 and counts["page_loads"] == 32 and counts["usd"] is None


async def test_an_old_row_gets_counts_on_read_and_stays_unchanged_in_the_database(js):
    async with db.session_factory()() as session:
        entry = await _run(session, missions.BROWSER, {"session_id": SID, "items": _items(1)})
        await session.commit()
        run_id = entry.id
    async with db.session_factory()() as session:
        entry = await session.get(MissionRun, run_id)
        view = missions.run_view(entry, missions.BROWSER,
                                 counts=await run_counts.counts_of(session, entry, missions.BROWSER))
        assert view["counts"]["items"] == 1 and view["seconds"] == 2700
        assert "counts" not in (await session.get(MissionRun, run_id)).started


async def test_the_counts_are_written_once_at_the_close(js):
    async with db.session_factory()() as session:
        entry = await _run(session, missions.BROWSER, {"session_id": SID, "items": _items(1)})
        await run_counts.stamp(session, entry, missions.BROWSER)
        first = dict(entry.started["counts"])
        await _attempts(session, 5)
        await session.flush()
        await run_counts.stamp(session, entry, missions.BROWSER)
        assert entry.started["counts"] == first, "a later look changes nothing"


async def test_refresh_stamps_a_run_its_kind_has_just_closed(js, monkeypatch):
    async with db.session_factory()() as session:
        entry = await _run(session, missions.RESEARCH, {"done": 4}, outcome="running", ended=None)

        async def settle(_session, run):  # the kind finds the work over and closes the run
            run.outcome, run.ended_at = "done", ENDED

        monkeypatch.setattr(missions.kind_of(missions.RESEARCH), "settle", settle)
        await missions.refresh(session, entry)
        assert entry.started["counts"]["items"] == 4 and entry.started["counts"]["seconds"] == 2700


async def test_a_scout_run_counts_the_spend_stored_under_the_scout_session_kind(js):
    async with db.session_factory()() as session:
        entry = await _run(session, missions.SCOUT, {"done": 2})
        session.add(AgentSpend(owner=OWNER, session_id="scout-1", kind="scout", cost_usd=3.5,
                               at=BEGAN + timedelta(minutes=10)))
        session.add(AgentSpend(owner=OWNER, session_id="researcher-1", kind="researcher", cost_usd=8.0,
                               at=BEGAN + timedelta(minutes=10)))
        await session.flush()
        counts = await run_counts.counts_of(session, entry, missions.SCOUT)
    assert counts["usd"] == 3.5
