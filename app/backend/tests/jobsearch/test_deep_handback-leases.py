"""The deep review's handback and lease defects (findings 8, 9, 22 orphan half, 29 release half, 31, 32, 56, 58, 59):
what a failed hand-back does to a runbook, the no-try wait, the block count, the tab marks, the orphan sweep."""

import asyncio
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.browser import handback as bh
from app.jobsearch.browser import items as bd
from app.jobsearch.browser import leases as bl
from app.jobsearch.browser import pace as bp
from app.jobsearch.models import BrowserDomain, BrowserItem
from app.jobsearch.work import hours
from app.sites import skills
from app.sites.models import Site
from tests.builders import ONE, WORKER, browser_world, hand_back, in_session, items, lease, next_item
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.jobsearch.test_browser_work import NOW, OWNER, _role

pytestmark = pytest.mark.usefixtures("the_queue_is_made_before_a_hand_out", "map_window_open", "example_world")

NO_TAB_NOTE = "the browser wouldn't open any tab (Target.createTarget failed), page never seen"


async def test_a_scan_that_failed_because_the_site_was_down_keeps_its_runbook(js):
    ids = await browser_world(extra_sites=False)
    item_id = await lease("scan", ONE, now=NOW)
    await hand_back(WORKER, item_id, "blocked", now=NOW, note="the site is down: connection timed out")
    async with db.session_factory()() as session:
        site = await session.get(Site, ids[ONE])
        assert await skills.current_skill(session, site.id) is not None, "a site that did not answer retires nothing"
    assert not await items(kind="map"), "and no map is queued for it"


async def test_a_map_that_failed_because_the_site_was_down_counts_no_try_toward_switching_it_off(js):
    ids = await browser_world(extra_sites=False, learned=False)
    item_id = await lease("map", ONE, now=NOW)
    await hand_back(WORKER, item_id, "blocked", now=NOW, note="the site is down: connection timed out")
    async with db.session_factory()() as session:
        assert not (await session.get(Site, ids[ONE])).learn_tries


async def test_a_second_no_tab_failure_with_the_same_words_the_same_day_waits_for_a_later_day(js):
    # was: went back in fifteen minutes however often it came. Now the same daily bound as every repeat failure
    # (docs/PRD.md 2.57.4): the second same-way failure of a day uses no try and waits for a later day's first tick.
    await browser_world(extra_sites=False)
    await _role(1)
    got = await next_item(WORKER, NOW)
    await hand_back(WORKER, got["item"]["item_id"], "not_found", now=NOW, note=NO_TAB_NOTE)
    first = (await items(kind="source"))[0]
    assert first.next_at == NOW + bh.TAB_RETRY, "the first no-tab failure still goes back in fifteen minutes"
    later = NOW + bh.TAB_RETRY + timedelta(seconds=1)
    again = await next_item(WORKER, later)
    await hand_back(WORKER, again["item"]["item_id"], "not_found", now=later, note=NO_TAB_NOTE)
    row = (await items(kind="source"))[0]
    assert row.tries == 0 and row.next_at > later + bh.TAB_RETRY
    assert hours.day_of(row.next_at) > hours.day_of(later)


def test_a_dead_page_worded_as_could_not_load_is_no_tab_that_never_opened():
    assert not bh._NO_TAB.search("the browser could not load the page: it showed an error")
    assert bh._NO_TAB.search("the browser would not open a tab")


async def test_a_failed_read_keeps_the_count_of_blocks_and_a_page_read_forgets_it(js):
    await browser_world(extra_sites=False)
    await _role(1)
    await _role(2)
    got = await next_item(WORKER, NOW)
    await hand_back(WORKER, got["item"]["item_id"], "blocked", now=NOW, note="a rate-limit page")
    after = NOW + timedelta(hours=1, seconds=1)
    got = await next_item(WORKER, after)
    await hand_back(WORKER, got["item"]["item_id"], "not_found", now=after, note=NO_TAB_NOTE)

    async def blocks() -> int:
        async with db.session_factory()() as session:
            return (await session.scalar(select(BrowserDomain).where(BrowserDomain.domain == "example.test"))).blocks

    assert await blocks() == 1, "no page was seen: the run of blocks goes on"
    later = after + timedelta(minutes=20)
    got = await next_item(WORKER, later)
    await hand_back(WORKER, got["item"]["item_id"], "not_found", now=later, note="no posting on the careers site")
    assert await blocks() == 0, "a page that was read ends it"


async def test_an_item_timed_out_clears_the_mark_of_a_tab_that_would_not_open(js):
    await browser_world(extra_sites=False)
    await _role(1)
    got = await next_item(WORKER, NOW)
    bh.note_tab_failed(got["item"]["item_id"])

    async def due(session):
        row = await session.scalar(select(BrowserItem).where(BrowserItem.id == uuid.UUID(got["item"]["item_id"])))
        row.due_by = NOW

    await in_session(WORKER, due)
    await in_session(WORKER, lambda s: bl.expire(s, OWNER, NOW + timedelta(seconds=5)))
    assert got["item"]["item_id"] not in bh._tab_failed


def test_a_timed_out_scan_leaves_words_in_the_run_line():
    started = {"items": [{"kind": "scan", "result": "unreadable", "domain": "x.test", "what": "Example Jobs",
                          "note": "timed out"}]}
    assert "Example Jobs" in bl.summary_words(started) and "time box" in bl.summary_words(started)


async def test_a_refusal_is_a_stop_though_the_page_address_holds_429(js):
    await browser_world(extra_sites=False)
    await _role(1)
    got = await next_item(WORKER, NOW)
    reply = await hand_back(WORKER, got["item"]["item_id"], "blocked", now=NOW, url="https://example.test/jobs/429",
                            note="a CAPTCHA wall stopped the page")
    assert "rests until" not in reply["note"] and "paused until" in reply["note"], reply["note"]


def test_the_apps_own_words_added_to_a_note_never_push_it_over_the_limit():
    suffix = "(the ping found the site down)"
    out = bh._with_suffix("x" * (bp.NOTE_MAX + 50), suffix)
    assert len(out) <= bp.NOTE_MAX and out.endswith(suffix)
    assert bh._with_suffix("short words", suffix) == f"short words {suffix}"


async def _code_lease(item_row_id, sid: str, until: datetime) -> None:
    async def put(session):
        row = await session.scalar(select(BrowserItem).where(BrowserItem.id == uuid.UUID(item_row_id)))
        row.state, row.leased_by, row.lease_until, row.due_by = bp.LEASED, sid, until, None

    await in_session(sid, put)


async def test_a_long_saved_search_lease_is_an_orphan_by_its_own_length(js, monkeypatch):
    await browser_world(extra_sites=False)
    await _role(1)
    got = await next_item(WORKER, NOW)
    item_id = got["item"]["item_id"]
    extra = timedelta(minutes=15)

    async def longer(session, owner, row):
        return extra

    monkeypatch.setattr(bd, "_saved_extra", longer)
    bp.code_running(OWNER, True)
    sid = "code-orphan"
    try:
        # taken 30 seconds ago: the turn is about to begin, not an orphan
        await _code_lease(item_id, sid, NOW + bp.LEASE + extra - timedelta(seconds=30))
        assert await in_session(sid, lambda s: bl.expire(s, OWNER, NOW)) == 0
        # taken 3 minutes ago by a worker in no turn: an orphan, though its lease is far from run out
        await _code_lease(item_id, sid, NOW + bp.LEASE + extra - timedelta(minutes=3))
        assert await in_session(sid, lambda s: bl.expire(s, OWNER, NOW)) == 1
    finally:
        bp.code_running(OWNER, False)


async def test_a_session_whose_item_goes_back_has_its_tab_closed(js, monkeypatch):
    from app.jobsearch.browser import session_tools

    closed: list[str] = []

    async def close_session(sid: str) -> bool:
        closed.append(sid)
        return True

    monkeypatch.setattr(session_tools, "close_session", close_session)
    await browser_world(extra_sites=False)
    await _role(1)
    await next_item(WORKER, NOW)
    await in_session(WORKER, lambda s: bl.release_session(s, OWNER, WORKER, "the session ended", NOW))
    await asyncio.sleep(0)
    assert closed == [WORKER]
