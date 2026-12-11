"""The browser queue follows "When it runs" (docs/PRD.md 25.10): its hand-outs, maps and recordings, the owner's
added work, a board's page reads and a repeated failure's wait are read from the grids of the missions they belong to
(Read in your browser; Read the employers' boards), not from one window. The grids here are real ones saved in the
owner's settings (the owner's zone is UTC in every test); only the feed is faked. Every name is made up."""

import uuid
from datetime import UTC, datetime

import pytest

from app import db
from app.jobsearch.browser import leases, takeable
from app.jobsearch.browser import pace as bp
from app.jobsearch.browser.takeable import Taker
from app.jobsearch.models import BrowserAttempt, BrowserItem
from app.jobsearch.profile.schema import WEEKDAYS
from tests.jobsearch.made_up_sites_b import made_up_boards  # noqa: F401 (used through pytestmark)
from tests.support import DEFAULT_OWNER as OWNER
from tests.support import save_settings

pytestmark = pytest.mark.usefixtures("made_up_boards")

BROWSER_BLOCK = datetime(2026, 11, 19, 3, 0, tzinfo=UTC)  # in the browser's 1 to 7 AM
MIDDAY = datetime(2026, 11, 19, 13, 0, tzinfo=UTC)  # in the boards' one hour, not the browser's
NOON_NEXT = datetime(2026, 11, 20, 13, 0, tzinfo=UTC)


def _item(key: str, *, kind: str = bp.SCAN, domain: str = "alpha.test", priority: int = 2, state: str = "waiting",
          at: datetime = BROWSER_BLOCK) -> BrowserItem:
    return BrowserItem(
        id=uuid.uuid5(uuid.NAMESPACE_URL, key), owner=OWNER, kind=kind, target=key,
        link=f"https://www.{domain}/jobs/{key}", domain=domain, state=state, tries=0, next_at=at, priority=priority,
        order_at=at, code_at=None, code_only=False, created_at=at)


async def _grids(*, browser=(1, 2, 3, 4, 5, 6), boards=(13,)) -> None:
    await save_settings(run_hours={"read_browser": {d: list(browser) for d in WEEKDAYS},
                                   "read_boards": {d: list(boards) for d in WEEKDAYS}})


async def _offered(at: datetime, *kinds: str) -> list[str]:
    taker = Taker(OWNER, bp.WORKER, tuple(kinds or (bp.SOURCE, bp.READ, bp.SCAN, bp.MAP, bp.RECORD, bp.LISTING)))
    async with db.session_factory()() as session:
        return sorted(row.target for row, _ in await takeable.ask(session, taker, at))


async def _seed(*rows: BrowserItem) -> None:
    async with db.session_factory()() as session:
        session.add_all(rows)
        await session.commit()


async def test_the_app_queued_backlog_is_handed_out_only_in_a_ticked_hour_of_the_browsers_grid(js, monkeypatch):
    monkeypatch.setattr(takeable, "feed_reading", lambda: False)
    await _grids()
    await _seed(_item("scan"), _item("owners", priority=0, kind=bp.READ, domain="beta.test"))
    assert await _offered(BROWSER_BLOCK) == ["owners", "scan"], "in its ticked block everything is taken"
    assert await _offered(MIDDAY) == ["owners"], "outside it the owner's item alone: another grid's hour opens nothing"


async def test_no_day_closes_the_queue_the_grid_decides_by_the_hour_of_each_day(js, monkeypatch):
    """Old: a day that was not one of the owner's search days offered nothing, whatever the item. New: there are no
    search days; a day's own row of the grid decides (PRD 25.10)."""
    monkeypatch.setattr(takeable, "feed_reading", lambda: False)
    thursday = {d: [3] if d == "thu" else [] for d in WEEKDAYS}
    await save_settings(run_hours={"read_browser": thursday})
    await _seed(_item("scan"))
    assert await _offered(BROWSER_BLOCK) == ["scan"], "Thursday 03:00 is ticked"
    assert await _offered(datetime(2026, 11, 20, 3, 0, tzinfo=UTC)) == [], "Friday 03:00 is not"


async def test_a_job_the_owner_added_waits_for_the_next_ticked_hour_of_the_browsers_grid(js, monkeypatch):
    monkeypatch.setattr(takeable, "feed_reading", lambda: False)
    await _grids()
    await _seed(_item("added", kind=bp.SOURCE, priority=bp.ADDED))
    assert await _offered(MIDDAY) == [], "not urgent: it waits"
    assert await _offered(BROWSER_BLOCK) == ["added"]
    async with db.session_factory()() as session:
        asked = Taker(OWNER, bp.WORKER, (bp.SOURCE,), owners_only=None)
        assert [r.target for r, _ in await takeable.ask(session, asked, BROWSER_BLOCK)] == ["added"]


async def test_maps_and_recordings_go_in_the_browsers_ticked_hours_and_not_the_boards(js, monkeypatch):
    monkeypatch.setattr(takeable, "feed_reading", lambda: False)
    await _grids()
    await _seed(_item("map", kind=bp.MAP, priority=1), _item("owners-map", kind=bp.MAP, priority=0, domain="beta.test"),
                _item("record", kind=bp.RECORD, priority=0, domain="gamma.test"))
    assert await _offered(MIDDAY) == [], "the boards' ticked hour holds no map, the owner's included"
    assert await _offered(BROWSER_BLOCK) == ["map", "owners-map", "record"]


async def test_a_boards_page_reads_follow_the_boards_grid_not_the_browsers(js, monkeypatch):
    """A board named in a runbook's `read_times` has its `listing` items taken in a ticked hour of Read the employers'
    boards; the rest of the backlog waits for the browser's own hours."""
    monkeypatch.setattr(takeable, "feed_reading", lambda: False)
    monkeypatch.setattr(takeable, "_read_time_domains", lambda: ("alpha.test",))
    await _grids()
    await _seed(_item("page", kind=bp.LISTING, domain="alpha.test"), _item("scan", domain="beta.test"))
    assert await _offered(MIDDAY) == ["page"], "the boards' hour takes the board's page reads, no other backlog"
    await _grids(boards=())
    assert await _offered(MIDDAY) == [], "with the boards' hour unticked the page reads wait too"
    assert await _offered(BROWSER_BLOCK) == ["page", "scan"]


async def test_the_second_same_failure_of_a_day_waits_for_the_first_ticked_hour_of_a_later_day(js):
    await save_settings(run_hours={"read_browser": {d: [9] for d in WEEKDAYS}})
    item = _item("again", kind=bp.READ, priority=0, state="leased")
    await _seed(item)
    async with db.session_factory()() as session:
        session.add(BrowserAttempt(owner=OWNER, item_id=item.id, kind=bp.READ, at=BROWSER_BLOCK, outcome=bp.UNREADABLE,
                                   note="only a preview shows"))
        await session.commit()
        row = await session.get(BrowserItem, item.id)
        same_day = await leases.repeats_today(session, row, bp.UNREADABLE, "only a preview shows", MIDDAY)
        next_day = await leases.repeats_today(session, row, bp.UNREADABLE, "only a preview shows", NOON_NEXT)
        other_words = await leases.repeats_today(session, row, bp.UNREADABLE, "a sign-in wall", MIDDAY)
    assert same_day == datetime(2026, 11, 20, 9, 0, tzinfo=UTC), "a later day's first ticked hour"
    assert next_day is None, "the earlier failure was another day's"
    assert other_words is None, "other words are a new failure"


async def test_pausing_search_activity_holds_the_browsers_scheduled_items_and_not_the_owners(js, monkeypatch):
    """Old: the queue looked only at the grid, so a paused schedule still handed out its items in a ticked hour. New:
    paused, the queue offers the owner's items alone (PRD 25.10; the audit of 2.44.0)."""
    from app.jobsearch.work import schedule_gate

    monkeypatch.setattr(takeable, "feed_reading", lambda: False)
    await _grids()
    await _seed(_item("scan"), _item("owners", priority=0, kind=bp.READ, domain="beta.test"))
    assert await _offered(BROWSER_BLOCK) == ["owners", "scan"]
    async with db.session_factory()() as session:
        await schedule_gate.pause(session, OWNER, BROWSER_BLOCK)
        await session.commit()
    assert await _offered(BROWSER_BLOCK) == ["owners"], "paused: the scheduled item waits for Resume"
