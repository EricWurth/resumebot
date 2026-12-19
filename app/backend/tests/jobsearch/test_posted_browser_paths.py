"""The posting date the page-browser paths already receive is kept (docs/PRD.md 28.9): a page's own `datePosted`, the
date words of its header, and the day a job system's feed gave. A date is never invented: a page that holds none leaves
`posted` empty. Every name, address and sentence is made up; no browser, no network."""

import json
from datetime import UTC, date, datetime

import pytest

from app import db
from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser import handback as browser_handback
from app.jobsearch.browser import link_held
from app.jobsearch.models import JobPosting, Opportunity
from app.jobsearch.postings import index as postings
from app.jobsearch.postings import text as posting_text
from tests.builders import WORKER, browser_world, next_item
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.jobsearch.test_browser_code import (
    CAREERS,
    CODE,
    NOW,
    _a_job_system_reading,
    _get,
    _sourced,
    no_browser,  # noqa: F401  (the fixture)
    posting_page,
    shows,
)
from tests.jobsearch.test_posting_text_fetch import WHOLE
from tests.support import DEFAULT_OWNER as OWNER
from tests.support import POSTING_WORDS

pytestmark = pytest.mark.usefixtures(
    "the_queue_is_made_before_a_hand_out", "map_window_open", "example_world", "no_browser")


def _with_date_posted(page: str, day: str) -> str:
    return page.replace('"description"', f'"datePosted": "{day}", "description"', 1)




@pytest.fixture
def page_read(no_browser):  # noqa: F811
    async def read(page: str) -> Opportunity:
        await browser_world(extra_sites=False)
        role_id = await _sourced(1)
        shows(no_browser, {CAREERS.format(n=1): (200, page)})
        assert await browser_code.code_once(OWNER, CODE, NOW) is True
        return await _get(Opportunity, role_id)

    return read


async def test_a_page_read_in_the_browser_keeps_the_date_posted_its_job_posting_holds(js, page_read):
    role = await page_read(_with_date_posted(posting_page(), "2026-10-03"))
    assert role.description or role.text_posting_id, "the text was kept"
    assert role.posted == date(2026, 10, 3)


async def test_a_page_read_in_the_browser_takes_the_date_words_of_its_header_when_the_block_has_no_date(js, page_read):
    role = await page_read(posting_page(body="<ul><li>Oakfield, ST</li><li>Date Posted 10/01/2026</li></ul>"))
    assert role.posted == date(2026, 10, 1), "the found day of the role is 1 October: the words may not run past it"


async def test_a_page_that_gives_no_date_leaves_the_posted_day_empty(js, page_read):
    role = await page_read(posting_page(body="<ul><li>Oakfield, ST</li><li>Full time</li></ul>"))
    assert role.description or role.text_posting_id
    assert role.posted is None


def _capture_page(day: str | None, header: str = "") -> bytes:
    described = "<p>" + WHOLE.replace("\n", "</p><p>") + "</p>"
    ld = {"@type": "JobPosting", "title": "Programs Lead", "description": described}
    if day:
        ld["datePosted"] = day
    return (f'<html><head><script type="application/ld+json">{json.dumps(ld)}</script></head><body>'
            f"<h1>Programs Lead</h1>{header}<div><p>{WHOLE.splitlines()[0]}</p></div></body></html>").encode()


async def _taken(page: bytes, *, own_text: bool = False):
    from tests.builders import analysis_setup
    from tests.jobsearch.test_posting_text_fetch import CAREER_PAGE

    ids = await analysis_setup(text=WHOLE if own_text else None)
    async with db.session_factory()() as session:
        role = await session.get(Opportunity, ids["Fabrikam"])
        role.found, role.posted = date(2026, 10, 15), None
        role.source_url, role.source_kind = CAREER_PAGE, "employer"
        got = await posting_text.take(session, role, posting_text.Capture(WHOLE, page=page),
                                      now=datetime(2026, 10, 15, 9, 0, tzinfo=UTC))
        return got, role.posted


async def test_a_captured_page_keeps_the_date_posted_of_its_job_posting(js):
    got, posted = await _taken(_capture_page("2026-10-07"))
    assert got == posting_text.FETCHED and posted == date(2026, 10, 7)


async def test_a_captured_page_takes_the_date_words_of_its_header_outside_the_description(js):
    header = "<ul><li>Oakfield, ST</li><li>Date Posted 10/07/2026</li></ul>"
    got, posted = await _taken(_capture_page(None, header))
    assert got == posting_text.FETCHED and posted == date(2026, 10, 7)


async def test_a_captured_page_with_no_date_anywhere_leaves_none(js):
    got, posted = await _taken(_capture_page(None, "<ul><li>Oakfield, ST</li></ul>"))
    assert got == posting_text.FETCHED and posted is None


async def test_a_page_kept_beside_a_text_the_role_already_holds_still_fills_an_empty_date(js):
    got, posted = await _taken(_capture_page("2026-10-07"), own_text=True)
    assert got == posting_text.HELD and posted == date(2026, 10, 7)


# --- the feed tier: the day the job system's own answer gave ---------------------------------------------------------


async def test_a_text_a_job_systems_feed_gave_the_code_worker_keeps_the_day_the_feed_gave(js, monkeypatch):
    await browser_world(extra_sites=False)
    role_id = await _sourced(1)
    link = CAREERS.format(n=1)
    _a_job_system_reading(monkeypatch, link, postings.Reading(POSTING_WORDS, {"posted": "2026-10-03"}, None))
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    assert (await _get(Opportunity, role_id)).posted == date(2026, 10, 3)


async def test_the_feed_that_gave_no_day_leaves_the_posted_day_empty(js, monkeypatch):
    await browser_world(extra_sites=False)
    role_id = await _sourced(1)
    _a_job_system_reading(monkeypatch, CAREERS.format(n=1), postings.Reading(POSTING_WORDS, {}, None))
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    assert (await _get(Opportunity, role_id)).posted is None


@pytest.mark.parametrize("gave,stored", [({"posted": "2026-10-03"}, date(2026, 10, 3)), ({}, None)],
                         ids=["the feed gave a day", "the feed gave none"])
async def test_a_job_added_by_its_link_is_stored_with_the_day_its_feed_gave(js, monkeypatch, gave, stored):
    await browser_world(extra_sites=False)
    link = CAREERS.format(n=1)
    async with db.session_factory()() as session:
        posting, made = await link_held.make_posting(session, OWNER, link, link)
        assert made
        await session.commit()

    async def read_from_the_feed(job, _hosts, _turn):
        assert job.named, "a job added by its link: what is read must name it"
        return {"result": "text", "text": POSTING_WORDS, "title": "Director of Programs", "company": "Umbrella Works",
                **gave}

    monkeypatch.setattr(browser_code, "read_by_code", read_from_the_feed)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    kept = await _get(JobPosting, posting.id)
    assert (kept.title, kept.company) == ("Director of Programs", "Umbrella Works")
    assert kept.posted == stored


async def test_a_session_can_never_send_a_posted_day_only_the_apps_own_code_can(js):
    import inspect

    from app.jobsearch.browser import mcp

    assert "posted" not in inspect.signature(mcp.browser_hand_back).parameters, "the door offers no such field"
    await browser_world(extra_sites=False)
    role_id = await _sourced(1)
    got = await next_item(WORKER, NOW)
    async with db.session_factory()() as session:
        await browser_handback.hand_back(session, OWNER, got["item"]["item_id"], "text", text=POSTING_WORDS,
                                         now=NOW, sid=WORKER, posted="2026-10-03")
        await session.commit()
    assert (await _get(Opportunity, role_id)).posted is None, "a session's hand-back carries no posted day"
