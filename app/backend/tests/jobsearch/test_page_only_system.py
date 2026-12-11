"""A job system read only in the page browser (its reader's `page_only`, PRD 28.5j, 2026-11-30): the browser queue and
Go's still-open check never make a plain call to it, and a rest or a stop of it holds its page reads like any other.
Found 2026-11-29 night: the whole system rested at 03:06 and its reads went on until 04:42. Fakes only: no browser, no
network."""

from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser import go_checks, rested_page
from app.jobsearch.fetch import host_stops
from app.jobsearch.postings import index as postings
from app.timeutil import aware
from tests.builders import browser_world, items
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.jobsearch.test_browser_code import (
    CAREERS,
    CODE,
    NOW,
    OWNER,
    _sourced,
    no_browser,  # noqa: F401  (a fixture)
    posting_page,
)

pytestmark = pytest.mark.usefixtures("the_queue_is_made_before_a_hand_out", "map_window_open", "example_world")


def _page_only_system(monkeypatch, link: str, *, page_only: bool = True) -> SimpleNamespace:
    """The link is on a job system whose reader is `page_only` (or, with False, is an ordinary one)."""
    reader = SimpleNamespace(page_only=page_only)
    stub = SimpleNamespace(read=SimpleNamespace(reader=reader), reader=reader, system="a-system", board=None,
                           drawn=True)
    real = browser_code.ats.parse
    monkeypatch.setattr(browser_code.ats, "parse", lambda url, *a, **k: stub if url == link else real(url, *a, **k))
    return stub


def test_a_page_only_system_is_not_one_whose_feed_rests_into_a_page_read(monkeypatch):
    link = CAREERS.format(n=1)
    _page_only_system(monkeypatch, link)
    rest = "rested until the next off hours"
    assert rested_page.page_only(link) and not rested_page.flagged(link)
    assert not rested_page.instead(link, "read", [rest])


def test_an_ordinary_job_system_still_reads_its_pages_while_its_feed_rests(monkeypatch):
    link = CAREERS.format(n=1)
    _page_only_system(monkeypatch, link, page_only=False)
    assert rested_page.flagged(link) and not rested_page.page_only(link)
    assert rested_page.instead(link, "read", ["rested until the next off hours"])


async def test_a_rest_of_a_page_only_system_holds_its_queue_items_untried(js, monkeypatch, no_browser):  # noqa: F811
    """Old: a rest of the system did not hold its page reads (they went on for hours). New: the item waits, untried,
    until the rest ends, and no page is opened."""
    await browser_world(extra_sites=False)
    await _sourced(1)
    link = CAREERS.format(n=1)
    ends = NOW + timedelta(hours=8)
    monkeypatch.setattr(host_stops, "_stopped", {"careers.northwind1.test": "rested until the next off hours"})
    monkeypatch.setattr(host_stops, "_ends", {"careers.northwind1.test": ends})
    _page_only_system(monkeypatch, link)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    assert (row.state, row.tries) == ("waiting", 0)
    assert aware(row.next_at) == ends
    assert no_browser.asked == []


async def test_a_page_only_system_item_is_read_on_its_page_with_no_plain_call(js, monkeypatch, no_browser):  # noqa: F811
    """Old: tier one asked the system's description route plain first. New: the page browser reads it, nothing plain."""
    await browser_world(extra_sites=False)
    await _sourced(1)
    link = CAREERS.format(n=1)
    no_browser.shown[link] = browser_code.Page(link, 200, posting_page())
    _page_only_system(monkeypatch, link)
    plain: list[str] = []

    async def asked(_fetch, address, *a, **k):
        plain.append(address)
        raise AssertionError("a plain read of a page-only system")

    monkeypatch.setattr(postings, "read_link", asked)
    await browser_code.code_once(OWNER, CODE, NOW)
    assert plain == []
    assert link in no_browser.asked


async def test_go_checks_a_page_only_posting_with_no_plain_call_and_leaves_it_to_the_browser(monkeypatch):
    """Old: Go's check asked the system's search and description routes plain. New: no plain call; the browser looks."""
    link = "https://careers.northwind1.test/jobs/1"
    stub = _page_only_system(monkeypatch, link)
    stub.read.board = SimpleNamespace(parts={})
    stub.read.posting = {"url": link}

    def never(*_a, **_k):
        raise AssertionError("a plain call to a page-only system")

    stub.read.reader.listed = never
    stub.read.reader.detail = never
    monkeypatch.setattr(go_checks.ats, "parse", browser_code.ats.parse)

    class NoFetch:
        def __getattr__(self, name):
            return never

    found, _ = await go_checks.open_state(NoFetch(), link, date(2026, 10, 9))
    assert found == go_checks.UNREADABLE
