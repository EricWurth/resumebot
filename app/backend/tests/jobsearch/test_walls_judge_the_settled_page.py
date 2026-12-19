"""A wall that clears is not a block; the page is judged after the wait (docs/PRD.md 28.5; the owner, 2026-11-24:
"we are hitting a lot of cloudflare walls i helped you click through"). Fakes only: no network, no browser."""

import uuid
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest

from app import db
from app.jobsearch.browser import camoufox as cf
from app.jobsearch.browser import code as bc
from app.jobsearch.browser.recipes import html_record, page_run, record_camoufox, tab_backend
from app.jobsearch.browser.recipes import record as recipe_record
from app.jobsearch.measures.pay_place import match_key
from app.jobsearch.models import Opportunity
from app.sites import feed_read, registry, skills
from tests.support import DEFAULT_OWNER as OWNER

HOST = "careers.example.test"
URL = f"https://{HOST}/job/R-1"


@pytest.fixture
def slept(monkeypatch):
    got: list[float] = []

    async def sleep(seconds):
        got.append(seconds)

    monkeypatch.setattr(bc, "sleep", sleep)
    return got


class Page:
    """A tab whose wall shows for `walls` looks of its text."""

    def __init__(self, walls: int) -> None:
        self.walls, self.looks, self.url = walls, 0, URL

    async def evaluate(self, expression):
        if expression == cf._PAGE_TEXT:
            self.looks += 1
            return "Performing security verification" if self.looks <= self.walls else "Jobs"
        return None


async def test_a_challenge_that_clears_after_six_seconds_is_cleared_and_one_that_stays_stops(slept):
    driver = cf.PageDriver.__new__(cf.PageDriver)
    assert await driver._wait_out_check(Page(3)) == cf.CLEARED
    assert slept == [cf.CHECK_LOOK_SECONDS] * 3
    slept.clear()
    assert await driver._wait_out_check(Page(10_000)) == cf.STAYS
    assert sum(slept) == cf.CHECK_WAIT_SECONDS


class Req:
    def __init__(self, kind, status):
        self.resource_type, self.status, self.url = kind, status, URL


class Resp:
    def __init__(self, status):
        self.status, self.url = status, URL
        self.request = SimpleNamespace(resource_type="document")


async def test_a_cleared_403_first_document_is_not_a_refusal_on_the_page_recording_path():
    class Driver:
        async def navigate(self, page, url):
            page.handler(Resp(403))  # the challenge's own answer
            return cf.Navigated(403, URL, [], cf.CLEARED, False)

    page = SimpleNamespace(handler=None, url=URL, on=lambda event, h: setattr(page, "handler", h)
                           if event == "response" else None)
    backend = tab_backend.CamoufoxBackend(Driver(), page)
    await backend.load(URL)
    run = page_run.Tab(backend)
    assert run.stop(HOST) is None and run.challenged() is None


async def test_a_cleared_403_document_is_not_a_refusal_on_the_data_recording_path():
    tools = record_camoufox.CamoufoxTools(SimpleNamespace(), HOST)
    tools.events = [{"method": "Network.responseReceived", "params": {
        "requestId": "c1", "type": "Document", "response": {"status": 403, "mimeType": "text/html"}}}]

    class Driver:
        async def navigate(self, tab, url):
            return cf.Navigated(403, URL, [], cf.CLEARED, False)

    tools.driver, tools._tab = Driver(), object()
    await tools.call("Page.navigate", {"url": URL}, "s")
    assert recipe_record.blocked_status(recipe_record.assemble(
        [{"method": "Network.requestWillBeSent", "params": {
            "requestId": "c1", "type": "Document", "request": {"method": "GET", "url": URL}}}, *tools.events])) is None


def test_the_page_after_a_challenge_is_the_one_judged_not_the_first_document():
    seen = [{"kind": "Document", "status": 403}, {"kind": "Document", "status": 200}]
    assert recipe_record.blocked_status(seen) is None
    assert recipe_record.blocked_status(seen[:1]) == 403


class Refused403(Exception):
    status = 403


async def test_a_plain_fetch_403_after_a_good_render_does_not_stop_the_host(monkeypatch):
    async def refused(fetch, recipe, link):
        raise skills.SkillError("example answered 403", 403)

    monkeypatch.setattr(html_record, "_whole_text", refused)
    recipe = {"kind": "html_posting", "host": HOST, "url_pattern": rf"https://{HOST}/job/(?P<ext_id>R-\d+)",
              "text": "div.body"}
    ok, why, status = await html_record.verify_posting(object(), recipe, URL)
    assert not ok and status is None and why.startswith(html_record.NEEDS_JS)


async def test_a_posting_recording_that_answers_a_bare_403_is_that_posting_gone_not_a_refusal():
    class Tab:
        tools, sid = object(), "s"

        async def go(self, url):
            return 403

    async def snap(tools, sid):
        return SimpleNamespace(url=URL, html="<html><body>Not allowed</body></html>")

    import app.jobsearch.browser.recipes.html_record as module
    module.recipe_interact.snapshot, before = snap, module.recipe_interact.snapshot
    try:
        recipe, why, status = await html_record.propose_posting(Tab(), object(), URL, HOST)
    finally:
        module.recipe_interact.snapshot = before
    assert recipe is None and status is None and "taken down" in why


async def test_no_posting_recording_is_asked_for_on_a_job_system_host_that_has_a_feed_reader(js, monkeypatch):
    async with db.session_factory()() as session:
        session.add(Opportunity(
            owner=OWNER, slug="r1", company="Acme", title="Director", match_key=match_key("Acme", "Director"),
            origin="scout", status="second_impression", found=date(2026, 10, 10), url=URL,
            sourced_at=datetime(2026, 10, 22, tzinfo=UTC), source_url=URL, source_kind="employer"))
        await session.commit()
    async with db.session_factory()() as session:
        assert await recipe_record.request_host(session, OWNER, HOST) is not None
        await session.rollback()
    monkeypatch.setattr(registry, "for_host", lambda host: SimpleNamespace(read={"kind": "request"}))
    monkeypatch.setattr(feed_read, "of", lambda runbook: object())
    async with db.session_factory()() as session:
        assert await recipe_record.request_host(session, OWNER, HOST, "again") is None
        assert await recipe_record.sample_posting(session, OWNER, HOST) is None
        assert uuid.uuid4()
