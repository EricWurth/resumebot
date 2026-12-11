"""The code-only part of the browser queue (a Followup needed role's source, read and listing items) follows the Follow
up grid; every other item of the queue keeps Read in your browser's (docs/PRD.md 25.10, the owner, 2026-12-03: "yes to
the split"). The grids are real ones saved in the owner's settings (the owner's zone is UTC in every test). Every name
is made up."""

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

BROWSER_ONLY = datetime(2026, 11, 19, 3, 0, tzinfo=UTC)  # ticked for Read in your browser only
FOLLOW_ONLY = datetime(2026, 11, 19, 9, 0, tzinfo=UTC)  # ticked for Follow up only
NEITHER = datetime(2026, 11, 19, 13, 0, tzinfo=UTC)


def _item(key: str, *, kind: str = bp.READ, domain: str = "alpha.test", priority: int = bp.BACKLOG,
          code_only: bool = False, state: str = "waiting", at: datetime = BROWSER_ONLY) -> BrowserItem:
    return BrowserItem(
        id=uuid.uuid5(uuid.NAMESPACE_URL, key), owner=OWNER, kind=kind, target=key,
        link=f"https://www.{domain}/jobs/{key}", domain=domain, state=state, tries=0, next_at=at, priority=priority,
        order_at=at, code_at=None, code_only=code_only, created_at=at)


async def _grids(*, browser=(1, 2, 3), follow=(9,)) -> None:
    await save_settings(run_hours={"read_browser": {d: list(browser) for d in WEEKDAYS},
                                   "followup": {d: list(follow) for d in WEEKDAYS}})


async def _seed(*rows: BrowserItem) -> None:
    async with db.session_factory()() as session:
        session.add_all(rows)
        await session.commit()


async def _offered(at: datetime, taker: Taker | None = None) -> list[str]:
    taker = taker or Taker(OWNER, bp.WORKER, (bp.SOURCE, bp.READ, bp.SCAN, bp.LISTING))
    async with db.session_factory()() as session:
        return sorted(row.target for row, _ in await takeable.ask(session, taker, at))


async def _seed_mixed() -> None:
    await _seed(_item("follow", code_only=True), _item("other"),
                _item("owners", priority=0, domain="beta.test", code_only=False))


async def test_a_followup_item_is_handed_out_in_a_followup_hour_when_the_browsers_grid_is_not_ticked(js, monkeypatch):
    monkeypatch.setattr(takeable, "feed_reading", lambda: False)
    await _grids()
    await _seed_mixed()
    assert await _offered(FOLLOW_ONLY, Taker.code(OWNER)) == ["follow", "owners"], "its own grid opens it, no other"


async def test_a_followup_item_waits_in_a_browser_hour_when_the_followup_grid_is_not_ticked(js, monkeypatch):
    monkeypatch.setattr(takeable, "feed_reading", lambda: False)
    await _grids()
    await _seed_mixed()
    assert await _offered(BROWSER_ONLY, Taker.code(OWNER)) == ["other", "owners"], "the browser's hour is not its hour"


async def test_the_other_backlog_keeps_the_browsers_grid_and_the_owners_items_go_at_any_hour(js, monkeypatch):
    monkeypatch.setattr(takeable, "feed_reading", lambda: False)
    await _grids()
    await _seed_mixed()
    assert await _offered(NEITHER, Taker.code(OWNER)) == ["owners"]
    assert await _offered(FOLLOW_ONLY, Taker.code(OWNER)) == ["follow", "owners"], "no other backlog in its hour"


async def test_a_session_is_never_handed_a_followup_item_in_either_grids_hour(js, monkeypatch):
    monkeypatch.setattr(takeable, "feed_reading", lambda: False)
    await _grids(browser=(1, 2, 3, 9))
    await _seed_mixed()
    session_taker = Taker(OWNER, bp.WORKER, (bp.SOURCE, bp.READ, bp.SCAN, bp.LISTING))
    assert await _offered(BROWSER_ONLY, session_taker) == ["other", "owners"]
    assert await _offered(FOLLOW_ONLY, session_taker) == ["other", "owners"]


async def test_overlapping_hours_open_both_parts_of_the_queue(js, monkeypatch):
    monkeypatch.setattr(takeable, "feed_reading", lambda: False)
    await _grids(browser=(3, 9), follow=(3,))
    await _seed_mixed()
    assert await _offered(BROWSER_ONLY, Taker.code(OWNER)) == ["follow", "other", "owners"]


async def test_a_followup_listing_item_follows_the_followup_grid_too(js, monkeypatch):
    monkeypatch.setattr(takeable, "feed_reading", lambda: False)
    await _grids()
    await _seed(_item("page", kind=bp.LISTING, code_only=True))
    assert await _offered(FOLLOW_ONLY, Taker.code(OWNER)) == ["page"]
    assert await _offered(BROWSER_ONLY, Taker.code(OWNER)) == []


async def test_pausing_search_activity_holds_the_followup_items_too(js, monkeypatch):
    from app.jobsearch.work import schedule_gate

    monkeypatch.setattr(takeable, "feed_reading", lambda: False)
    await _grids()
    await _seed_mixed()
    async with db.session_factory()() as session:
        await schedule_gate.pause(session, OWNER, FOLLOW_ONLY)
        await session.commit()
    assert await _offered(FOLLOW_ONLY, Taker.code(OWNER)) == ["owners"]


async def test_the_second_same_failure_of_a_followup_item_waits_for_a_later_day_in_the_followup_grid(js):
    await save_settings(run_hours={"read_browser": {d: [9] for d in WEEKDAYS}, "followup": {d: [4] for d in WEEKDAYS}})
    item = _item("again", code_only=True, state="leased")
    await _seed(item)
    async with db.session_factory()() as session:
        session.add(BrowserAttempt(owner=OWNER, item_id=item.id, kind=bp.READ, at=BROWSER_ONLY, outcome=bp.UNREADABLE,
                                   note="only a preview shows"))
        await session.commit()
        row = await session.get(BrowserItem, item.id)
        got = await leases.repeats_today(session, row, bp.UNREADABLE, "only a preview shows", NEITHER)
    assert got == datetime(2026, 11, 20, 4, 0, tzinfo=UTC), "the Follow up grid's first ticked hour of a later day"
