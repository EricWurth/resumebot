"""A record item of a page of the page browser goes to `record_by_code` as for a browser host, not to
`refused_by_code` (the runbook board's own browser). Fake driver: no browser, no network."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app import db
from app.jobsearch.browser import camoufox as cf
from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser import pace as bp
from app.jobsearch.browser.recipes import record as recipe_record
from app.jobsearch.models import BrowserItem
from tests.builders import browser_world
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.jobsearch.test_camoufox_code_worker import FakeDriver
from tests.support import DEFAULT_OWNER as OWNER

pytestmark = pytest.mark.usefixtures("example_world", "map_window_open")  # the item is put in by hand

NOW = datetime(2026, 10, 9, 22, 0, tzinfo=UTC)
CODE = "code-test0001"
HOST = "careers.northwind1.test"


@pytest.fixture(autouse=True)
def camoufox_host(monkeypatch):
    FakeDriver.made, FakeDriver.pages, FakeDriver.gate = [], {}, None
    monkeypatch.setattr(cf, "_shared", cf.SharedBrowser(make=FakeDriver, idle=60))

    async def instant(seconds):
        return None

    monkeypatch.setattr(browser_code, "sleep", instant)
    yield


async def test_a_record_item_of_a_page_goes_to_record_by_code_as_for_a_browser_host(js, monkeypatch):
    await browser_world(extra_sites=False)
    asked: list[tuple[str, str]] = []

    async def recorded(owner, site):
        asked.append((owner, site))
        return {"result": bp.FAILED, "note": "recorded by the fake"}

    monkeypatch.setattr(recipe_record, "record_by_code", recorded)
    async with db.session_factory()() as session:
        session.add(BrowserItem(
            id=uuid.uuid5(uuid.NAMESPACE_URL, "rec"), owner=OWNER, kind=bp.RECORD, target="chosen-site",
            site="chosen-site", link=f"https://{HOST}/jobs", domain=HOST, state="waiting", tries=0, next_at=NOW,
            priority=0, order_at=NOW, created_at=NOW))
        await session.commit()
    bp.code_running(OWNER, True)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    assert asked == [(OWNER, "chosen-site")], "not refused as a board's own browser"


async def test_a_record_item_whose_tab_crashed_twice_is_settled_for_good(js, monkeypatch):
    await browser_world(extra_sites=False)

    async def crash(owner, site):
        raise browser_code.PageCrashed("a tab of the page browser crashed")

    monkeypatch.setattr(recipe_record, "record_by_code", crash)
    async with db.session_factory()() as session:
        session.add(BrowserItem(
            id=uuid.uuid5(uuid.NAMESPACE_URL, "rec2"), owner=OWNER, kind=bp.RECORD, target="chosen-site",
            site="chosen-site", link=f"https://{HOST}/jobs", domain=HOST, state="waiting", tries=0, next_at=NOW,
            priority=0, order_at=NOW, created_at=NOW))
        await session.commit()
    bp.code_running(OWNER, True)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    async with db.session_factory()() as session:
        row = await session.get(BrowserItem, uuid.uuid5(uuid.NAMESPACE_URL, "rec2"))
        assert (row.state, row.tries, row.last_note) == ("waiting", 1, browser_code.CRASH_NOTE)
    later = NOW + timedelta(days=3)
    assert await browser_code.code_once(OWNER, CODE, later) is True
    async with db.session_factory()() as session:
        row = await session.get(BrowserItem, uuid.uuid5(uuid.NAMESPACE_URL, "rec2"))
        assert (row.state, row.last_note) == ("stuck", browser_code.CRASH_TWICE_NOTE)
