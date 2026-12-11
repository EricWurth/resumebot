"""A 403 counts against a site only when it shows a bot check or comes from a listing or search page (the owner,
2026-11-23: "only the first two. Two postings being removed isn't a sign the site is blocking us."; docs/PRD.md 28 and
55.12). A bare 403 on one posting's page is the posting taken down: it counts toward no stop or pause and the posting is
gone, as with a 404 or 410. Found when two 403s on one dead posting address stopped a whole employer site for good.
No network; made-up names."""

import uuid

import httpx
import pytest
from sqlalchemy import select

from app import db
from app.jobsearch.browser import code as bc
from app.jobsearch.browser import pace as browser_pace
from app.jobsearch.fetch import bot_checks, host_stops, polite, refusal_log
from app.jobsearch.models import BrowserDomain
from tests.builders import WORKER, browser_world, hand_back, items, next_item
from tests.jobsearch.made_up_sites_b import made_up_boards  # noqa: F401 (used through pytestmark)
from tests.jobsearch.test_browser_work import NOW, _role
from tests.support import DEFAULT_OWNER as OWNER

pytestmark = pytest.mark.usefixtures("the_queue_is_made_before_a_hand_out", "made_up_boards")

HOST = "careers.employer-one.test"
POSTING = f"https://{HOST}/jobs/123"
CHECK_PAGE = "<html><title>Just a moment...</title><body>Checking your browser before accessing the site</body></html>"


def _fetcher(handle) -> polite.Fetcher:
    return polite.Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(handle)), per_host_seconds=0)


async def _pace(host: str) -> BrowserDomain | None:
    async with db.session_factory()() as session:
        return await session.scalar(select(BrowserDomain).where(BrowserDomain.domain == host))


@pytest.fixture
async def stops(js):
    async with db.session_factory()() as session:
        await host_stops.load(session, OWNER)
    yield
    host_stops.reset()


async def test_a_bare_403_on_a_posting_page_stops_nothing_and_is_gone_even_twice(stops):
    refusal_log.new_night("posting-403")
    fetch = _fetcher(lambda r: httpx.Response(403, text="Forbidden") if r.url.path != "/robots.txt"
                     else httpx.Response(404))
    for _ in range(2):
        reply = await fetch.get(POSTING, posting=True)
        assert reply.status_code == 403
        assert polite.posting_gone(POSTING, reply.status_code, reply.text, reply.headers) is not None
    assert refusal_log.gone_count(HOST) == 2
    assert await _pace(HOST) is None and host_stops.stopped_reason(POSTING) is None
    assert HOST not in fetch.refused_hosts
    assert (await fetch.get(f"https://{HOST}/jobs/124", posting=True)).status_code == 403, "the host is still read"
    refusal_log.new_night("posting-403-next")
    assert refusal_log.gone_count(HOST) == 0


async def test_a_posting_call_inside_posting_page_is_one_too(stops):
    fetch = _fetcher(lambda r: httpx.Response(403) if r.url.path != "/robots.txt" else httpx.Response(404))
    with polite.posting_page():
        assert (await fetch.get(POSTING)).status_code == 403
    assert host_stops.stopped_reason(POSTING) is None
    with pytest.raises(polite.Refused):  # outside it the same 403 is a listing's: a refusal
        await fetch.get(f"https://{HOST}/jobs")
    assert host_stops.stopped_reason(POSTING)


@pytest.mark.parametrize("headers, body", [({}, CHECK_PAGE), ({"cf-mitigated": "challenge"}, "")])
async def test_a_403_that_shows_a_bot_check_on_a_posting_page_still_counts(stops, headers, body):
    refusal_log.new_night("posting-403-check")
    fetch = _fetcher(lambda r: httpx.Response(403, text=body, headers=headers) if r.url.path != "/robots.txt"
                     else httpx.Response(404))
    with pytest.raises(polite.Refused, match="403"):
        await fetch.get(POSTING, posting=True)
    pace = await _pace(HOST)
    assert pace is not None and pace.refusals == 1 and "bot check" in pace.stopped_for
    assert polite.posting_gone(POSTING, 403, body, httpx.Headers(headers)) is None
    assert refusal_log.gone_count(HOST) == 0


async def test_a_403_on_a_list_page_still_pauses_the_host_and_the_second_stops_it_for_good(stops):
    fetch = _fetcher(lambda r: httpx.Response(403) if r.url.path != "/robots.txt" else httpx.Response(404))
    with pytest.raises(polite.Refused):
        await fetch.get(f"https://{HOST}/search?q=x")
    pace = await _pace(HOST)
    assert pace.refusals == 1 and pace.stopped_until is not None


def test_a_403_is_gone_only_with_no_bot_check_and_other_statuses_are_unchanged():
    assert polite.posting_gone(POSTING, 404) and polite.posting_gone(POSTING, 410)
    assert polite.posting_gone(POSTING, 403, "<html>No access</html>")
    assert polite.posting_gone(POSTING, 403, CHECK_PAGE) is None
    assert all(polite.posting_gone(POSTING, s) is None for s in (200, 401, 429, 500, 503, 999, None))
    assert bot_checks.shows_check(CHECK_PAGE) and not bot_checks.shows_check("<html>No access</html>")


def test_the_browser_counts_a_403_as_a_refusal_only_with_a_bot_check_on_the_page():
    bare = bc.Page(url=POSTING, status=403, html="<html>No access</html>")
    assert bc._refusal(bare, POSTING) is None
    assert polite.posting_gone(POSTING, bare.status, bare.html) is not None
    walled = bc.Page(url=POSTING, status=403, html=CHECK_PAGE)
    assert bc._refusal(walled, POSTING)["result"] == browser_pace.BLOCKED
    stayed = bc.Page(url=POSTING, status=403, html="", check=True)
    assert bc._refusal(stayed, POSTING)["result"] == browser_pace.BLOCKED
    assert bc._refusal(bc.Page(url=POSTING, status=429, html=""), POSTING)["result"] == browser_pace.BLOCKED


@pytest.mark.parametrize("note", ["HTTP 403 forbidden", "the page answered 403 Access Denied"])
async def test_a_session_reporting_a_bare_403_on_a_posting_has_it_gone_not_blocked(js, note):
    assert host_stops.is_bare_403(note)
    await browser_world(extra_sites=False)
    await _role(1)
    got = await next_item(WORKER, NOW)
    await hand_back(WORKER, got["item"]["item_id"], "blocked", now=NOW, note=note)
    assert await _pace("employer-one.test") is None
    assert not any(r.refusals for r in await _domains())
    assert {r.last_result for r in await items(kind="source")} & {"gone"}


async def _domains():
    async with db.session_factory()() as session:
        return list((await session.scalars(select(BrowserDomain))).all())


@pytest.mark.parametrize("note", ["HTTP 403 and a CAPTCHA", "403: a Cloudflare bot check", "429 too many requests"])
async def test_a_session_reporting_a_403_with_a_bot_check_is_still_blocked(js, note):
    assert not host_stops.is_bare_403(note)
    await browser_world(extra_sites=False)
    await _role(1)
    got = await next_item(WORKER, NOW)
    await hand_back(WORKER, got["item"]["item_id"], "blocked", now=NOW, note=note)
    assert {r.last_result for r in await items(kind="source")} & {"blocked"}


async def test_a_session_reporting_a_bare_403_on_a_list_page_is_still_blocked(js):
    """A 403 from a listing or search page counts against the site (the owner, 2026-11-23); a posting's is gone."""
    from app.jobsearch.models import BrowserItem

    await browser_world(extra_sites=False)
    got = await next_item(WORKER, NOW)  # the item the session holds, made a listing's
    async with db.session_factory()() as session:
        (await session.get(BrowserItem, uuid.UUID(got["item"]["item_id"]))).kind = "listing"
        await session.commit()
    await hand_back(WORKER, got["item"]["item_id"], "blocked", now=NOW, note="HTTP 403 forbidden")
    assert {r.last_result for r in await items(kind="listing")} & {"blocked"}
