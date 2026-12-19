"""A posting-page (listing) item whose page fails the browser is a counted try, as a recording's is (PRD 48.14; the
owner, 2026-11-22: page reads in the board's browser stop retrying for ever). A browser that is not there, or that was
closed whole, uses no try. Fake reader: no browser, no network."""

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser import pace as bp
from app.jobsearch.browser import queue as bq
from app.jobsearch.models import BrowserItem, Opportunity
from app.jobsearch.profile import schema as profile_schema
from tests.builders import browser_world
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.support import DEFAULT_OWNER as OWNER

pytestmark = pytest.mark.usefixtures("example_world")

NOW = datetime(2026, 10, 9, 22, 0, tzinfo=UTC)
CODE = "code-test0002"
HOST = "careers.northwind1.test"


@pytest.fixture(autouse=True)
def chosen(monkeypatch):
    async def instant(seconds):
        return None

    monkeypatch.setattr(browser_code, "sleep", instant)
    yield


async def _tries(monkeypatch, reader, turns: int):
    await browser_world(extra_sites=False)

    async def not_made(*args, **kwargs) -> int:
        return 0

    monkeypatch.setattr(bq, "refresh", not_made)  # the queue is not asked to remake or drop items: the test's own stays
    async with db.session_factory()() as session:
        role = Opportunity(owner=OWNER, slug="role-1", company="Northwind Cooperative", title="Operations Lead",
                           status="followup_needed", origin="scout", match_key="northwind|operations-lead",
                           found=date(2026, 11, 1))
        session.add(role)
        await session.flush()
        session.add(BrowserItem(
            id=uuid.uuid5(uuid.NAMESPACE_URL, "listing"), owner=OWNER, kind=bp.LISTING, target=str(role.id),
            role_id=role.id, link=f"https://{HOST}/jobs/7001", domain=HOST, state="waiting",
            tries=0, next_at=NOW, priority=0, order_at=NOW, created_at=NOW))
        await session.commit()
    monkeypatch.setattr(browser_code, "listing_by_code", reader)
    bp.code_running(OWNER, True)
    for turn in range(turns):
        await browser_code.code_once(OWNER, CODE, NOW + timedelta(hours=25 * turn))
    async with db.session_factory()() as session:
        return await session.scalar(select(BrowserItem).where(BrowserItem.kind == bp.LISTING))


def _raising(fault):
    async def read(job, owner=None):
        raise fault

    return read


@pytest.mark.parametrize("fault", [
    browser_code.BrowserUnavailable("the page could not be asked: Page.evaluate: Target crashed"),
])
async def test_a_listing_whose_page_fails_the_browser_is_given_up_after_the_usual_tries(js, monkeypatch, fault):
    item = await _tries(monkeypatch, _raising(fault), profile_schema.UNREADABLE_TRIES + 2)
    assert (item.tries, item.state) == (profile_schema.UNREADABLE_TRIES, "stuck")
    assert item.last_result == bp.UNREADABLE and item.last_note


async def test_a_listing_whose_page_cannot_be_loaded_waits_for_a_later_day_and_is_never_given_up(js, monkeypatch):
    """Was a counted try, given up after the usual tries and closed as noise; now (the owner, 2026-12-08: "yes count
    it like a site that's down"; PRD 28.5, 28.5c, 48.14) it uses no try and waits for a later day, however often."""
    fault = browser_code.PageUnloadable(
        "a page of the page browser would not load: Page.goto: Timeout 60000ms exceeded")
    item = await _tries(monkeypatch, _raising(fault), profile_schema.UNREADABLE_TRIES + 2)
    assert (item.tries, item.state) == (0, "waiting")
    assert item.last_result == bp.UNREADABLE and item.last_note.startswith(bp.NO_LOAD_NOTE)


@pytest.mark.parametrize("text", ["browser has been closed", "BrowserContext.new_page: context has been closed",
                                  "not connected"])
async def test_a_listing_read_while_the_browser_is_gone_uses_no_try(js, monkeypatch, text):
    item = await _tries(monkeypatch, _raising(browser_code.BrowserUnavailable(text)), 4)
    assert (item.state, item.tries) == ("waiting", 0)


def test_a_whole_browser_close_is_not_the_pages_fault():
    assert browser_code._page_fault(browser_code.BrowserUnavailable("the page could not be asked: x")) is True
    assert browser_code._page_fault(browser_code.BrowserUnavailable(
        "the page could not be asked: Page.evaluate: Target page, context or browser has been closed")) is True
    whole = RuntimeError("Browser.new_page: Browser has been closed")
    err = browser_code.BrowserUnavailable("the page could not be asked: x")
    err.__cause__ = whole
    assert browser_code._page_fault(err) is False


async def test_a_listing_that_reads_is_unchanged(js, monkeypatch):
    async def read(job, owner=None):
        return {"result": bp.UNREADABLE, "note": "nothing to show"}

    item = await _tries(monkeypatch, read, 1)
    assert item.tries == 1 and item.last_note == "nothing to show"


def test_a_page_call_that_got_no_answer_is_the_pages_fault_and_counts_a_try():
    from app.jobsearch.browser.recipes import tab_backend

    for said in ("the page did not answer Runtime.evaluate within 10 seconds",
                 "the page browser did not answer Back within 10 seconds"):
        assert browser_code._page_fault(tab_backend.StepTimeout(said))
