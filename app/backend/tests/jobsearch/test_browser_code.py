"""The app's code tries browser items first, the sessions' page digest, and the time box per item
(the browser work spec, "Code first, a digest, time boxes"; `browser/code.py`, `browser/items.py`). The extractors
read generic fixture pages (an embedded JobPosting present, absent or partial; a board listing's Apply). No test reaches
the network or a browser: the polite fetch answers from a mock and the app's browser is a stand-in. Every name, address
and sentence is made up."""

import asyncio
import hashlib
import json
import uuid
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import stages
from app.jobsearch.browser import code as browser_code
from app.jobsearch.browser import items as bd
from app.jobsearch.browser import pace as bp
from app.jobsearch.browser import pace as browser_pace
from app.jobsearch.browser import queue as bq
from app.jobsearch.browser import reader as br
from app.jobsearch.browser import takeable
from app.jobsearch.fetch import polite
from app.jobsearch.fetch.polite import Fetcher
from app.jobsearch.measures.pay_place import match_key
from app.jobsearch.models import (
    BrowserAttempt,
    BrowserDomain,
    BrowserItem,
    JobPosting,
    MissionRun,
    Opportunity,
    RawPosting,
)
from app.jobsearch.profile import schema as profile_schema
from app.jobsearch.research import analysis
from app.timeutil import aware
from tests.builders import (
    ONE,
    PATHFINDER,
    WORKER,
    WORKER_B,
    browser_card,
    browser_world,
    hand_back,
    in_session,
    items,
    next_item,
    scan_hand_in,
)
from tests.jobsearch.example_world import example_world  # noqa: F401  (the fixture)
from tests.jobsearch.test_browser_work import _hard_pass
from tests.jobsearch.text_layers import role_text
from tests.support import DEFAULT_OWNER as OWNER
from tests.support import POSTING_WORDS

pytestmark = pytest.mark.usefixtures("the_queue_is_made_before_a_hand_out", "map_window_open", "example_world")

NOW = datetime(2026, 10, 9, 22, 0, tzinfo=UTC)
CODE = "code-test0001"
EMPLOYER = "https://boards.feedsys.test/initech1/jobs/401"
CAREERS = "https://careers.northwind{n}.test/jobs/{n}"
BOARD_LINK = "https://www.board.test/jobs/view/{n}"
DESCRIPTION = "<p>" + POSTING_WORDS.replace("\n", "<br>") + "</p>"


def posting_page(title: str | None = "Programs Director 1", company: str | None = "Initech 1",
                 description: str | None = DESCRIPTION, body: str = "") -> str:
    """A page that embeds a schema.org JobPosting with the fields given (None leaves one out)."""
    ld = {"@context": "https://schema.org", "@type": "JobPosting", "title": title,
          "hiringOrganization": {"@type": "Organization", "name": company} if company else None,
          "description": description, "jobLocation": {"@type": "Place", "address": {"addressLocality": "Springdale"}}}
    ld = {k: v for k, v in ld.items() if v is not None}
    return (f'<html><head><title>{title or "Jobs"}</title><script type="application/ld+json">{json.dumps(ld)}'
            f"</script></head><body><h1>{title or 'Jobs'}</h1>{body}</body></html>")


BARE_PAGE = "<html><head><title>Careers</title></head><body><div id='app'>Loading</div></body></html>"


SAFETY_LINK = ('<a class="jobs-apply-button" href="https://www.board.test/safety/go/?url='
               'https%3A%2F%2Fjobs.slugsys.test%2Finitech1%2Fabc-123&amp;trk=x">Apply on company site</a>')


@pytest.fixture(autouse=True)
def no_browser(monkeypatch):
    """The app's browser is never reached: a test that needs a page says what it shows (`pages`)."""
    shown: dict[str, browser_code.Page] = {}
    asked: list[str] = []

    async def open_page(url: str) -> browser_code.Page:
        asked.append(url)
        if url not in shown:
            raise browser_code.BrowserUnavailable("no browser in tests")
        return shown[url]

    async def no_wait(_seconds: float) -> None:
        return None

    monkeypatch.setattr(browser_code, "open_page", open_page)
    monkeypatch.setattr(browser_code, "sleep", no_wait)
    yield type("Pages", (), {"shown": shown, "asked": asked})
    bp.code_running(OWNER, False)


def shows(no_browser, pages: dict[str, tuple[int, str]]) -> None:
    """The page browser shows each address as (status, page); an address not named is not shown (no browser)."""
    for url, (status, body) in pages.items():
        no_browser.shown[url] = browser_code.Page(url, status, body)


def serve(monkeypatch, pages: dict[str, tuple[int, str]]) -> list[str]:
    """The polite fetch answers each address with (status, page); robots.txt is absent; any other is a 404."""
    seen: list[str] = []

    def route(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        seen.append(str(request.url))
        status, body = pages.get(str(request.url), (404, "Not found"))
        return httpx.Response(status, text=body, headers={"content-type": "text/html"})

    monkeypatch.setattr(polite, "make", lambda: Fetcher(
        httpx.AsyncClient(transport=httpx.MockTransport(route)), per_host_seconds=0))
    return seen


async def _role(n: int, **fields) -> uuid.UUID:
    async with db.session_factory()() as session:
        role = Opportunity(**{
            "owner": OWNER, "slug": f"role-{n}", "company": f"Initech {n}", "title": f"Programs Director {n}",
            "match_key": match_key(f"Initech {n}", f"Programs Director {n}"), "origin": "scout",
                "status": "second_impression",
            "found": date(2026, 10, n), "url": f"https://www.{ONE}/jobs/view/{1000 + n}", "sourced_at": None,
            **fields})
        session.add(role)
        await session.commit()
        return role.id


async def _sourced(n: int) -> uuid.UUID:
    """A Sourced role with no text: a `read` item at its employer's page."""
    link = CAREERS.format(n=n)
    return await _role(n, url=link, board_url=f"https://www.{ONE}/jobs/view/{1000 + n}", source_url=link,
                       source_kind="employer", sourced_at=NOW, analysis_state=analysis.NO_TEXT)


async def _get(model, key):
    async with db.session_factory()() as session:
        return await session.get(model, key)


async def _heartbeat(sid: str, now: datetime) -> dict:
    return await in_session(sid, lambda s: bd.heartbeat(s, OWNER, now))


# --- the extractors -------------------------------------------------------------------------------------------------


def test_an_embedded_job_posting_gives_its_whole_description_title_and_company():
    facts = browser_code.posting_facts(posting_page())
    assert (facts["title"], facts["company"]) == ("Programs Director 1", "Initech 1")
    assert browser_code.whole_text(facts["text"]) == facts["text"]
    assert "Five years of programs experience" in facts["text"] and "keep the books in order" in facts["text"]


def test_a_page_without_one_gives_nothing_and_nothing_is_guessed_from_its_markup():
    assert browser_code.posting_facts(BARE_PAGE) == {}
    assert browser_code.posting_facts(f"<html><body><h1>Programs Director 1</h1>{DESCRIPTION}</body></html>") == {}


def test_a_partial_job_posting_is_never_taken_as_whole():
    no_text = browser_code.posting_facts(posting_page(description=None))
    assert "text" not in no_text and no_text["title"] == "Programs Director 1"
    short = browser_code.posting_facts(posting_page(description="<p>Lead the programs team.</p>"))
    assert browser_code.whole_text(short.get("text")) is None
    cut = browser_code.posting_facts(posting_page(description=DESCRIPTION + "<p>... see more</p>"))
    assert browser_code.whole_text(cut.get("text")) is None


# --- code first: read -----------------------------------------------------------------------------------------------


async def test_while_code_runs_a_read_waits_for_it_and_its_embedded_posting_is_kept_with_no_session(
        js, monkeypatch, no_browser):
    await browser_world(extra_sites=False)
    role_id = await _sourced(1)
    shows(no_browser, {CAREERS.format(n=1): (200, posting_page())})
    bp.code_running(OWNER, True)
    got = await next_item(WORKER, NOW)
    assert got.get("item", {}).get("kind") != "read", "no session is given a read before the app's code tries it"
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    assert no_browser.asked == [CAREERS.format(n=1)], "one page, in the page browser"
    role = await _get(Opportunity, role_id)
    assert "Five years of programs experience" in (role.description or "")
    row = (await items(kind="read"))[0]
    assert (row.state, row.last_result, row.leased_by) == ("done", "text", None)
    async with db.session_factory()() as session:
        runs = (await session.scalars(select(MissionRun))).all()
    assert all((r.started or {}).get("session_id") != CODE for r in runs), "the app's code opens no run"


async def test_a_page_that_answers_404_is_gone(js, monkeypatch, no_browser):
    await browser_world(extra_sites=False)
    role_id = await _sourced(1)
    shows(no_browser, {CAREERS.format(n=1): (404, "Not found")})
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    assert (row.state, row.last_result) == ("done", "gone")
    assert "HTTP 404" in (row.last_note or "") and (await _get(Opportunity, role_id)).status != "found"


async def test_a_page_is_read_in_the_page_browser_with_no_fetch_first(js, monkeypatch, no_browser):
    await browser_world(extra_sites=False)
    role_id = await _sourced(1)
    seen = serve(monkeypatch, {})
    no_browser.shown[CAREERS.format(n=1)] = browser_code.Page(CAREERS.format(n=1), 200, posting_page())
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    assert no_browser.asked == [CAREERS.format(n=1)] and seen == [], "the page browser is the only reader of the page"
    assert "Five years of programs experience" in ((await _get(Opportunity, role_id)).description or "")


async def test_another_jobs_posting_or_no_whole_text_goes_to_a_session_with_no_try_used(js, monkeypatch, no_browser):
    await browser_world(extra_sites=False)
    await _sourced(1)
    shows(no_browser, {CAREERS.format(n=1): (200, posting_page(title="Head Chef"))})
    bp.code_running(OWNER, True)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    assert (row.state, row.tries, row.code_at) == ("waiting", 0, NOW)
    got = await next_item(WORKER, NOW + timedelta(seconds=20))
    assert got["item"]["kind"] == "read", "now a session reads it"
    async with db.session_factory()() as session:
        attempt = (await session.scalars(select(BrowserAttempt).where(BrowserAttempt.session_id == CODE))).one()
    assert attempt.outcome == "no_result" and "passed it on" in attempt.note


async def test_a_retried_item_is_tried_by_code_first_again(js, monkeypatch, no_browser):
    await browser_world(extra_sites=False)
    await _sourced(1)
    shows(no_browser, {CAREERS.format(n=1): (200, BARE_PAGE)})
    await browser_code.code_once(OWNER, CODE, NOW)
    got = await next_item(WORKER, NOW + timedelta(seconds=20))
    await hand_back(WORKER, got["item"]["item_id"], "unreadable", now=NOW + timedelta(seconds=30),
                    note="only a preview shows")
    row = (await items(kind="read"))[0]
    assert row.tries == 1 and row.code_at is None


# --- code first: source on a board ----------------------------------------------------------------------------------


async def test_a_role_sourced_at_its_easy_apply_listing_is_not_queued_for_the_browser_again(js):
    """The listing is the source (the owner, 2026-10-22): once recorded it is neither sourced nor read again."""
    await browser_world(extra_sites=False)
    link = f"https://www.{ONE}/jobs/view/1001"
    await _role(1, url=link, board_url=link, source_url=link, source_kind="board", sourced_at=NOW, description=None,
                analysis_state=analysis.NO_TEXT)
    async with db.session_factory()() as session:
        await bq.refresh(session, OWNER, NOW)
        await session.commit()
    assert await items(kind="source") == [] and await items(kind="read") == []


async def test_a_role_is_followed_to_its_employers_posting_on_deck_or_with_no_text_and_never_between(js):
    """The owner, 2026-10-22: sourcing is the second pass's alone, so no stage before it queued a
    source item (roles in Followup needed and First Impression had one). Changed 2026-11-03 (PRD
    32.6): a role in Followup needed has no text, so nothing ranks it and it never goes on deck: many sat there for
    good. It is sourced too, last in the queue. A role in Landing Zone, Cleansed Data or First Impression holds its
    text, or is about to, and is still not sourced before it goes on deck."""
    await browser_world(extra_sites=False)
    for n, (stage, description) in enumerate((
            ("landing_zone", None), ("cleansed_data", None), ("first_impression", None),
            ("first_impression", POSTING_WORDS)), 1):
        await _role(n, status=stage, description=description)
    followup = await _role(8, status="followup_needed", description=None)
    on_deck = await _role(9, status="second_impression", description=POSTING_WORDS)
    async with db.session_factory()() as session:
        await bq.refresh(session, OWNER, NOW)
        await session.commit()
    queued = {r.role_id: r.priority for r in await items(kind="source")}
    assert queued == {on_deck: 1, followup: bp.BACKLOG}, "on deck, or in Followup needed behind it: no stage between"


async def test_a_source_on_a_job_board_the_owner_lists_is_left_to_a_session_with_no_fetch(js, monkeypatch):
    """Changed 2026-10-22 (the code-first source now looks at every source not on a board it knows by name): code
    passes a listing on the owner's own job site on at once, reading nothing."""
    await browser_world(extra_sites=False)
    await _role(1)  # on the made-up board ONE
    seen = serve(monkeypatch, {})
    bp.code_running(OWNER, True)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    assert seen == [], "a job board's page is never read by the app's fetch"
    assert (await next_item(WORKER, NOW + timedelta(seconds=20)))["item"]["kind"] == "source"


# --- code first: a page's own text, a source at the employer's page, what is kept of a domain -----------------------


def static_page(title: str = "Programs Director 1", words: str = POSTING_WORDS, extra: str = "") -> str:
    """A posting page that embeds no JobPosting: its text is in the HTML, under its title, with browser around it."""
    return (f"<html><head><title>{title} | Northwind</title></head><body><nav>Home Careers Log in</nav>"
            f"<main><h1>{title}</h1><p>{words.replace(chr(10), '<br>')}</p>{extra}</main>"
            "<footer>Cookies Privacy</footer></body></html>")


def test_a_page_with_no_embedded_posting_gives_its_main_text_when_its_heading_is_this_job():
    job = browser_code.Job("i", "read", CAREERS.format(n=1), "northwind1.test", "Programs Director 1", False)
    got = browser_code._from_page(static_page(), job)
    assert got is not None and "Five years of programs experience" in got["text"] and "Log in" not in got["text"]
    assert browser_code._from_page(static_page(title="Head Chef"), job) is None, "another job's page"


def test_a_heading_that_carries_the_job_number_after_the_title_is_still_this_job():
    job = browser_code.Job("i", "read", CAREERS.format(n=1), "northwind1.test", "Programs Director 1", False)
    page = static_page().replace("Programs Director 1 | Northwind", "Programs Director 1 - United States - 4401")
    page = page.replace("<h1>Programs Director 1</h1>", "<h1>Northwind</h1>")
    assert browser_code._from_page(page, job) is not None


def test_a_page_that_lists_many_jobs_is_not_this_jobs_text():
    job = browser_code.Job("i", "read", CAREERS.format(n=1), "northwind1.test", "Programs Director 1", False)
    listing = static_page(title="Open roles", extra="<ul><li>Programs Director 1</li><li>Head Chef</li></ul>")
    assert browser_code._from_page(listing, job) is None


def test_a_job_added_by_its_link_is_not_read_from_the_pages_text_alone():
    job = browser_code.Job("i", "read", CAREERS.format(n=1), "northwind1.test", None, True)
    assert browser_code._from_page(static_page(), job) is None, "its title and company must come with the text"


async def test_a_pages_main_text_is_kept_with_the_page_as_the_raw_copy_and_no_session(js, monkeypatch, no_browser):
    await browser_world(extra_sites=False)
    role_id = await _sourced(1)
    async with db.session_factory()() as session:  # the role's listing, found before its text was read
        session.add(JobPosting(
            owner=OWNER, employer_id=uuid.uuid4(), ats="feedsys", ext_id="a-1", company="Initech 1",
            title="Programs Director 1", match_key=match_key("Initech 1", "Programs Director 1"),
            opportunity_id=role_id, url=CAREERS.format(n=1), first_seen=NOW, last_seen=NOW, links=[]))
        await session.commit()
    page = static_page()
    shows(no_browser, {CAREERS.format(n=1): (200, page)})
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    assert "Five years of programs experience" in await role_text(role_id), "the role names its posting for the text"
    assert (await items(kind="read"))[0].state == "done"
    async with db.session_factory()() as session:
        raws = (await session.scalars(select(RawPosting))).all()
    assert [(r.reader, r.content_type) for r in raws] == [("code:page", "text/html")]
    assert raws[0].body == b"" and raws[0].body_sha256 == hashlib.sha256(page.encode()).hexdigest()
    assert raws[0].body_bytes == len(page.encode()), "the page's hash and size are kept, not the page"


async def test_a_role_is_sourced_at_its_employers_own_page_when_the_page_holds_the_whole_posting(
        js, monkeypatch, no_browser):
    await browser_world(extra_sites=False)
    link = CAREERS.format(n=2)
    role_id = await _role(2, url=link, board_url=None)
    shows(no_browser, {link: (200, static_page(title="Programs Director 2"))})
    async with db.session_factory()() as session:
        await bq.refresh(session, OWNER, NOW)
        await session.commit()
    row = (await items(kind="source"))[0]
    assert row.link == link and takeable.code_first(row)
    bp.code_running(OWNER, True)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    role = await _get(Opportunity, role_id)
    assert (role.source_url, role.source_kind) == (link, "employer")
    assert "Five years of programs experience" in (role.description or "")
    assert (await items(kind="source"))[0].last_result == "found"


# --- the code checker is seen and named -------------------------------------------------------------------------------


# --- the digest -----------------------------------------------------------------------------------------------------


async def test_the_digests_whole_text_can_be_handed_back_by_reference_and_still_passes_the_whole_posting_check(
        js, monkeypatch, no_browser):
    await browser_world(extra_sites=False)
    await _sourced(1)
    shows(no_browser, {CAREERS.format(n=1): (200, posting_page(title="Head Chef"))})
    bp.code_running(OWNER, True)
    await browser_code.code_once(OWNER, CODE, NOW)  # code passes it on to a session
    got = await next_item(WORKER, NOW + timedelta(seconds=20))
    item_id = got["item"]["item_id"]
    link = got["item"]["link"]

    async def by_reference(url=None):
        return await in_session(WORKER, lambda s: browser_code.digest_text(s, OWNER, item_id, url))

    with pytest.raises(br.BrowserError, match="no whole text from browser.page_digest"):
        await by_reference()
    no_browser.shown[link] = browser_code.Page(link, 200, posting_page())
    digested = await in_session(WORKER, lambda s: browser_code.page_digest(s, OWNER, link, NOW))
    assert digested["text_whole"] is True
    assert await by_reference() == digested["text"], "the text the page extract captured, read by code"
    with pytest.raises(br.BrowserError, match="no whole text from browser.page_digest"):
        await by_reference("https://careers.other.test/jobs/9")
    with pytest.raises(br.BrowserError, match="not the item you hold"):
        await in_session(WORKER, lambda s: browser_code.digest_text(s, OWNER, "other-item"))
    await hand_back(WORKER, item_id, "text", now=NOW + timedelta(seconds=30), text=await by_reference())
    assert (await items(kind="read"))[0].state == "done"


async def test_a_digest_read_that_times_out_says_the_sites_page_took_too_long_not_that_the_browser_was_missing(
        js, monkeypatch, no_browser):
    """Labels only (reliability 19): the digest's timeout is the page's, and the note says so. Uses a 0.01 s box."""
    await browser_world(extra_sites=False)
    await _sourced(1)
    shows(no_browser, {CAREERS.format(n=1): (200, posting_page(title="Head Chef"))})
    bp.code_running(OWNER, True)
    await browser_code.code_once(OWNER, CODE, NOW)
    got = await next_item(WORKER, NOW + timedelta(seconds=20))
    link = got["item"]["link"]

    async def never(_url):
        await asyncio.Event().wait()

    monkeypatch.setattr(browser_code, "open_page", never)
    monkeypatch.setattr(browser_code, "DIGEST_SECONDS", 0.01)
    with pytest.raises(browser_pace.BrowserWorkError) as caught:
        await in_session(WORKER, lambda s: browser_code.page_digest(s, OWNER, link, NOW))
    assert "took too long" in str(caught.value) and "was not available" not in str(caught.value)


# --- the time box per item ------------------------------------------------------------------------------------------


async def test_the_time_box_of_an_item_is_the_owners_setting_by_kind(js):
    """Agent Settings (docs/PRD.md 16.6): the minutes a source item may take are the owner's; the lease's
    `due_by` and the time the worker is told both follow it, and an item past the new box is handed back."""
    await browser_world(extra_sites=False)
    await _hard_pass(source_item_minutes=9)
    await _role(1)
    got = await next_item(WORKER, NOW)
    assert got["item"]["timebox_minutes"] == 9
    assert (await items(kind="source"))[0].due_by == NOW + timedelta(minutes=9)
    assert (await _heartbeat(WORKER, NOW + timedelta(minutes=8)))["holding"] is True
    assert (await _heartbeat(WORKER, NOW + timedelta(minutes=10)))["holding"] is False


async def test_an_item_past_its_time_box_is_handed_back_as_timed_out_and_tried_again(js):
    await browser_world(extra_sites=False)
    role_id = await _role(1)
    got = await next_item(WORKER, NOW)
    assert got["item"]["timebox_minutes"] == 5
    assert (await _heartbeat(WORKER, NOW + timedelta(minutes=4)))["holding"] is True
    late = await _heartbeat(WORKER, NOW + timedelta(minutes=6))
    assert late["holding"] is False and "time box" in late["next"]
    row = (await items(kind="source"))[0]
    assert (row.state, row.tries, row.last_result, row.last_note) == ("waiting", 1, "not_found", "timed out")
    assert row.next_at == NOW + timedelta(minutes=6) + timedelta(hours=profile_schema.UNREADABLE_RETRY_HOURS)
    with pytest.raises(br.BrowserError, match="time box"):
        await hand_back(WORKER, got["item"]["item_id"], "not_found", now=NOW + timedelta(minutes=7), note="none here")
    when = NOW + timedelta(minutes=6)
    for _ in range(2):  # the next two daily tries time out too
        when += timedelta(hours=profile_schema.UNREADABLE_RETRY_HOURS) + timedelta(minutes=1)
        again = await next_item(WORKER_B, when)
        assert again["item"]["item_id"] == got["item"]["item_id"], "retried, nothing dropped"
        when += timedelta(minutes=6)
        await _heartbeat(WORKER_B, when)
    row = (await items(kind="source"))[0]
    assert row.state == "stuck" and (await _get(Opportunity, role_id)).browser_note == "timed out"
    async with db.session_factory()() as session:
        outcomes = (await session.scalars(select(BrowserAttempt.note).where(
            BrowserAttempt.outcome == "not_found"))).all()
    assert outcomes == ["timed out"] * 3


async def test_a_read_times_out_as_unreadable_and_a_scan_ends_as_it_stands(js):
    await browser_world(extra_sites=False)
    await _sourced(1)
    got = await next_item(WORKER, NOW)
    assert got["item"]["kind"] == "read"
    await _heartbeat(WORKER, NOW + timedelta(minutes=6))
    assert (await items(kind="read"))[0].last_result == "unreadable"
    assert (await next_item(WORKER_B, NOW + timedelta(seconds=20)))["item"]["kind"] == "scan"
    handed = await scan_hand_in([browser_card(7)], sid=WORKER_B, now=NOW + timedelta(minutes=1))
    assert handed["ok"], handed
    await _heartbeat(WORKER_B, NOW + timedelta(minutes=9))
    assert (await _heartbeat(WORKER_B, NOW + timedelta(minutes=14)))["holding"] is True, "a scan has 15 minutes"
    await _heartbeat(WORKER_B, NOW + timedelta(minutes=16))
    scan = (await items(kind="scan", target=ONE))[0]
    assert (scan.state, scan.last_note) == ("done", "timed out")
    async with db.session_factory()() as session:
        assert (await session.scalars(select(JobPosting))).all(), "what the scan handed in is kept"


async def test_a_result_handed_back_before_anything_timed_the_item_out_is_still_taken(js):
    await browser_world(extra_sites=False)
    role_id = await _role(1)
    got = await next_item(WORKER, NOW)
    reply = await hand_back(WORKER, got["item"]["item_id"], "found", now=NOW + timedelta(minutes=7), url=EMPLOYER)
    assert reply["item"] == "done" and (await _get(Opportunity, role_id)).source_url == EMPLOYER


async def test_a_map_has_no_time_box(js):
    await browser_world(extra_sites=False, learned=False, added_by="owner")
    got = await next_item(PATHFINDER, NOW)
    assert got["item"]["kind"] == "map" and "timebox_minutes" not in got["item"]
    for minute in range(9, 91, 9):
        assert (await _heartbeat(PATHFINDER, NOW + timedelta(minutes=minute)))["holding"] is True
    row = (await items(kind="map"))[0]
    assert row.state == "leased" and row.due_by is None


async def test_the_lease_running_out_is_still_no_result_not_a_time_out(js):
    await browser_world(extra_sites=False)
    await _role(1)
    got = await next_item(WORKER, NOW)
    other = await next_item(WORKER_B, NOW + timedelta(minutes=11))
    assert other["item"]["item_id"] == got["item"]["item_id"]
    async with db.session_factory()() as session:
        row = await session.get(BrowserItem, uuid.UUID(got["item"]["item_id"]))
        assert row is not None and row.tries == 0


async def test_a_timed_out_scan_comes_back_on_the_sites_usual_cadence(js):
    await browser_world(extra_sites=False)
    assert (await next_item(WORKER, NOW))["item"]["kind"] == "scan"
    await _heartbeat(WORKER, NOW + timedelta(minutes=9))
    await _heartbeat(WORKER, NOW + timedelta(minutes=16))
    scan = (await items(kind="scan", target=ONE))[0]
    assert (scan.state, scan.done_at) == ("done", NOW + timedelta(minutes=16))
    back = NOW + timedelta(minutes=16) + bq.scan_every()
    await in_session(WORKER, lambda s: bq.refresh(s, OWNER, back))
    assert (await items(kind="scan", target=ONE))[0].state == "waiting", "no later than a finished scan's next one"


async def test_a_scan_comes_back_after_the_owners_scan_again_hours(js, monkeypatch):
    """Old: every 8 hours, fixed in code (`SCAN_EVERY`). New: the owner's `scan_again_hours` (default 8), read at the
    next plan; the work queue's hook (`bq.scan_every`) follows it."""
    monkeypatch.setattr(bq, "_scan_every", bq._scan_every)  # put back after the test
    await browser_world(extra_sites=False)
    assert (await next_item(WORKER, NOW))["item"]["kind"] == "scan"
    await _heartbeat(WORKER, NOW + timedelta(minutes=9))
    await _heartbeat(WORKER, NOW + timedelta(minutes=16))
    done = NOW + timedelta(minutes=16)
    await in_session(WORKER, lambda s: bq.refresh(s, OWNER, done + timedelta(hours=7)))
    assert (await items(kind="scan", target=ONE))[0].state == "done", "unset: eight hours, not seven"
    assert bq.scan_every() == timedelta(hours=8)
    await _hard_pass(scan_again_hours=3)
    await in_session(WORKER, lambda s: bq.refresh(s, OWNER, done + timedelta(hours=4)))
    assert (await items(kind="scan", target=ONE))[0].state == "waiting", "the owner's three hours have passed"
    assert bq.scan_every() == timedelta(hours=3)


async def test_the_digest_holds_no_connection_while_it_waits_for_the_pace_or_the_page(js, monkeypatch, no_browser):
    await browser_world(extra_sites=False)
    await _role(1)
    link = CAREERS.format(n=1)
    no_browser.shown[link] = browser_code.Page(link, 200, posting_page(body=SAFETY_LINK))
    await next_item(WORKER, NOW)
    held: list[tuple[str, int]] = []
    shown_page = browser_code.open_page

    async def waits(_seconds: float) -> None:
        held.append(("pace", db.engine().pool.checkedout()))

    async def loads(url: str):
        held.append(("page", db.engine().pool.checkedout()))
        return await shown_page(url)

    monkeypatch.setattr(browser_code, "sleep", waits)
    monkeypatch.setattr(browser_code, "open_page", loads)
    monkeypatch.setattr(bp, "gap", lambda: timedelta(seconds=9))
    await in_session(WORKER, lambda s: browser_code.page_digest(s, OWNER, link, NOW))
    await in_session(WORKER, lambda s: browser_code.page_digest(s, OWNER, link, NOW))  # the second must wait its turn
    assert ("pace", 0) in held and ("page", 0) in held and all(n == 0 for _, n in held), held


def _a_job_system_whose_own_route_robots_txt_refuses(monkeypatch, link: str) -> None:
    """The link is a job system's posting whose reader reads one posting alone, and the reader's own route is the one
    robots.txt asks not to read."""
    from types import SimpleNamespace

    from app.jobsearch.postings import index as postings

    real = browser_code.ats.parse
    stub = SimpleNamespace(read=object(), reader=object(), system="a-system", board=None)
    monkeypatch.setattr(browser_code.ats, "parse", lambda url: stub if url == link else real(url))

    async def refused(_fetch, _link):
        return postings.Reading(None, {}, None, None, "robots.txt on api.example.test asks not to read /v1/postings/1")

    monkeypatch.setattr(postings, "read_link", refused)


async def test_a_refusal_of_the_job_systems_own_route_is_read_on_by_the_next_reader(js, monkeypatch, no_browser):
    """Old: the generic unreadable note, and three tries closed the role as noise. New: the reader's own route being
    refused says nothing of the posting, so the page is read the next way (the app's browser) and the role is read."""
    await browser_world(extra_sites=False)
    role_id = await _sourced(1)
    link = CAREERS.format(n=1)
    serve(monkeypatch, {link: (200, BARE_PAGE)})
    _a_job_system_whose_own_route_robots_txt_refuses(monkeypatch, link)
    no_browser.shown[link] = browser_code.Page(link, 200, posting_page())
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    assert no_browser.asked == [link], "the next reader opened the page"
    assert "Five years of programs experience" in ((await _get(Opportunity, role_id)).description or "")


async def test_a_feed_closed_item_whose_page_gives_no_text_is_kept_not_closed_as_noise(js, monkeypatch, no_browser):
    """Old: robots.txt closed the feed, the page gave no text, and the generic note let the role be closed as noise.
    New: the note starts with the feed-closed note, which the hand-back keeps."""
    from app.jobsearch.postings import noise

    await browser_world(extra_sites=False)
    role_id = await _sourced(1)
    link = CAREERS.format(n=1)
    serve(monkeypatch, {link: (200, BARE_PAGE)})
    _a_job_system_whose_own_route_robots_txt_refuses(monkeypatch, link)
    no_browser.shown[link] = browser_code.Page(link, 200, BARE_PAGE)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    notes = await _notes_of_the_code_worker()
    assert any(note.startswith(noise.FEED_CLOSED_NOTE) and "no JobPosting description" in note for note in notes), notes
    assert (await _get(Opportunity, role_id)).status not in stages.CLOSED


def _a_job_system_reading(monkeypatch, link: str, reading, *, by_code: bool = True) -> None:
    """The link is a job system's posting whose own route answers `reading` (or, with `by_code` False, a link no reader
    of ours reads)."""
    from types import SimpleNamespace

    from app.jobsearch.postings import index as postings

    real = browser_code.ats.parse
    stub = SimpleNamespace(read=object() if by_code else None, reader=object() if by_code else None,
                           system="a-system", board=None)
    monkeypatch.setattr(browser_code.ats, "parse", lambda url: stub if url == link else real(url))

    async def answered(_fetch, _link):
        return reading

    monkeypatch.setattr(postings, "read_link", answered)


async def _notes_of_the_code_worker() -> list[str]:
    async with db.session_factory()() as session:
        return list((await session.scalars(select(BrowserAttempt.note).where(BrowserAttempt.session_id == CODE))).all())


async def test_a_read_of_a_stopped_host_waits_with_no_try_and_no_session_is_handed_it(js, monkeypatch, no_browser):
    """Old (since 2.18.0): the item was passed on to a session, which read the host the app's stop rested. New: it waits
    for the stop to end, no try used, and no browser is opened."""
    from app.jobsearch.postings import index as postings

    await browser_world(extra_sites=False)
    await _sourced(1)
    link = CAREERS.format(n=1)
    serve(monkeypatch, {link: (200, BARE_PAGE)})
    _a_job_system_reading(monkeypatch, link, postings.Reading(None, {}, None, None, None, "the host rests"))
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    assert (row.state, row.tries) == ("waiting", 0)
    assert row.next_at is not None and row.next_at > NOW, "it waits, to be asked again later"
    assert no_browser.asked == [], "no page was opened around the stop"
    assert not any("passed it on" in note for note in await _notes_of_the_code_worker())


async def test_a_read_code_could_not_look_at_on_a_code_read_system_waits_with_no_try_not_passed_on(
        js, monkeypatch, no_browser):
    """Old (since 2.18.0): a time out or an absent browser passed the item to a session. New (as app 2.17.3): it is
    settled for code to try again, and no try is used."""
    from app.jobsearch.postings import index as postings

    await browser_world(extra_sites=False)
    await _sourced(1)
    link = CAREERS.format(n=1)
    serve(monkeypatch, {link: (200, BARE_PAGE)})
    _a_job_system_reading(monkeypatch, link, postings.Reading(None, {}, None))  # no browser: unavailable
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    assert (row.state, row.tries) == ("waiting", 0)
    assert not any("passed it on" in note for note in await _notes_of_the_code_worker())


async def test_a_read_of_a_link_no_reader_of_ours_reads_is_still_passed_on_to_a_session(js, monkeypatch, no_browser):
    from app.jobsearch.postings import index as postings

    await browser_world(extra_sites=False)
    await _sourced(1)
    link = CAREERS.format(n=1)
    serve(monkeypatch, {link: (200, BARE_PAGE)})
    _a_job_system_reading(monkeypatch, link, postings.Reading(None, {}, None), by_code=False)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    assert any("passed it on" in note for note in await _notes_of_the_code_worker())


async def test_the_digest_refuses_a_stopped_host_and_opens_no_page(js, monkeypatch, no_browser):
    from app.jobsearch.fetch import host_stops

    await browser_world(extra_sites=False)
    await _role(1)
    link = CAREERS.format(n=1)
    no_browser.shown[link] = browser_code.Page(link, 200, posting_page(body=SAFETY_LINK))
    await next_item(WORKER, NOW)
    opened: list[str] = []
    shown_page = browser_code.open_page

    async def loads(url: str):
        opened.append(url)
        return await shown_page(url)

    monkeypatch.setattr(browser_code, "open_page", loads)
    digested = await in_session(WORKER, lambda s: browser_code.page_digest(s, OWNER, link, NOW))
    assert digested["ok"] is True and opened == [link], "an unstopped host is read as before"
    opened.clear()

    async def stop(s):
        await host_stops.stop(s, OWNER, host_stops.scope_key(link), NOW, "a refusal", rest=True)

    await in_session(WORKER, stop)
    with pytest.raises(bp.BrowserWorkError, match="stopped or resting"):
        await in_session(WORKER, lambda s: browser_code.page_digest(s, OWNER, link, NOW))
    assert opened == []


async def test_the_digest_refuses_a_page_of_a_board_stopped_on_a_shared_host(js, monkeypatch, no_browser):
    """A stop kept for one employer's board (`host|board`) is seen by the digest, which asks with the address
    (PRD 28.5, a refusal is counted and stopped per employer board on a shared host)."""
    from app.jobsearch.fetch import host_stops
    from app.sites import registry

    await browser_world(extra_sites=False)
    await _role(1)
    link = CAREERS.format(n=1)
    no_browser.shown[link] = browser_code.Page(link, 200, posting_page(body=SAFETY_LINK))
    await next_item(WORKER, NOW)
    monkeypatch.setattr(registry, "stop_scope_of", lambda host: "first_path_segment")
    opened: list[str] = []

    async def loads(url: str):
        opened.append(url)
        raise AssertionError("a stopped board's page must not be loaded")

    monkeypatch.setattr(browser_code, "open_page", loads)

    async def stop(s):
        await host_stops.stop(s, OWNER, host_stops.scope_key(link), NOW, "a refusal", rest=True)

    await in_session(WORKER, stop)
    with pytest.raises(bp.BrowserWorkError, match="stopped or resting"):
        await in_session(WORKER, lambda s: browser_code.page_digest(s, OWNER, link, NOW))
    assert opened == []


async def test_an_item_read_while_its_host_rests_waits_until_the_rest_ends_not_fifteen_minutes(
        js, monkeypatch, no_browser):
    """Old: an item that met a rest waited the browser's 15 minutes, so the code worker re-took it about 15 times a
    night and logged an 'unreadable' attempt each time (found 2026-11-24). New: it waits until the rest ends."""
    from app.jobsearch.fetch import host_stops
    from app.jobsearch.postings import index as postings

    await browser_world(extra_sites=False)
    await _sourced(1)
    link = CAREERS.format(n=1)
    ends = NOW + timedelta(hours=8)
    monkeypatch.setattr(host_stops, "_stopped", {"careers.northwind1.test": "rested until the next off hours"})
    monkeypatch.setattr(host_stops, "_ends", {"careers.northwind1.test": ends})
    serve(monkeypatch, {link: (200, BARE_PAGE)})
    _a_job_system_reading(monkeypatch, link, postings.Reading(None, {}, None, None, None, "the host rests"))
    # A rest of a job system's feed is read on its page now (2.40.0); this link is on no job system, so a rest holds it.
    monkeypatch.setattr(browser_code.rested_page, "flagged", lambda _link: False)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    assert (row.state, row.tries) == ("waiting", 0)
    assert aware(row.next_at) == ends


async def test_an_item_whose_path_robots_txt_refuses_waits_for_robots_txt_to_be_read_again(
        js, monkeypatch, no_browser):
    """Old: waited 15 minutes and was re-taken all night, a refused path about 15 times (found 2026-11-24). New: it
    waits for the time a robots.txt is kept (`polite.ROBOTS_CACHE`), then asks again."""
    await browser_world(extra_sites=False)
    await _sourced(1)
    link = CAREERS.format(n=1)
    from types import SimpleNamespace

    serve(monkeypatch, {link: (200, BARE_PAGE)})
    real = browser_code.ats.parse
    monkeypatch.setattr(browser_code.ats, "parse",
                        lambda url: SimpleNamespace(read=object(), reader=object(), system="a-system", board=None)
                        if url == link else real(url))
    monkeypatch.setattr(browser_code, "_feed", lambda found: True)

    async def by_feed(job, _found):
        job.stopped = "robots.txt on api.example.test asks not to read /v1/companies/A/postings/1"
        return None

    monkeypatch.setattr(browser_code, "_read_by_feed", by_feed)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    assert (row.state, row.tries) == ("waiting", 0)
    assert aware(row.next_at) == NOW + polite.ROBOTS_CACHE


# --- once a wall goes up, nothing tries it again that night -----------------------------------------------------------


async def _attempts_of(kind: str = "read") -> list[BrowserAttempt]:
    async with db.session_factory()() as session:
        return list((await session.scalars(select(BrowserAttempt).order_by(BrowserAttempt.at))).all())


async def test_an_item_leased_just_before_its_host_rested_is_released_untried_with_no_attempt_and_no_fetch(
        js, monkeypatch, no_browser):
    """Old: an item whose host (or job system) rested between its lease and its read was settled 'unreadable' with the
    rest's words, an attempt row each time (708, 559 and 711 on three nights). New: it goes back to waiting untried,
    until the rest ends, and neither a fetch nor an attempt is made (the owner, 2026-11-24: "Once walls start to go
    up, we should avoid spending cycles beaitng our head against the desk")."""
    from app.jobsearch.fetch import host_stops

    await browser_world(extra_sites=False)
    await _sourced(1)
    link = CAREERS.format(n=1)
    ends = NOW + timedelta(hours=8)
    monkeypatch.setattr(host_stops, "_stopped", {"careers.northwind1.test": "rested until the next off hours"})
    monkeypatch.setattr(host_stops, "_ends", {"careers.northwind1.test": ends})
    seen = serve(monkeypatch, {link: (200, BARE_PAGE)})
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    assert (row.state, row.tries, row.leased_by) == ("waiting", 0, None)
    assert aware(row.next_at) == ends
    assert await _attempts_of() == [], "no attempt row: nothing was tried"
    assert seen == [] and no_browser.asked == [], "nothing was fetched and no page was opened"


async def test_nothing_is_leased_or_tried_on_a_host_the_record_holds_a_rest_for(js, monkeypatch, no_browser):
    """The code worker and a session are offered no item of a resting host, so no attempt is written and nothing is
    fetched; the item waits, untried, and is offered again once the rest ends."""
    await browser_world(extra_sites=False)
    await _sourced(1)
    async with db.session_factory()() as session:
        session.add(BrowserDomain(owner=OWNER, domain="careers.northwind1.test", blocks=0, stopped_at=NOW,
                                  stopped_for="rested until the next off hours",
                                  stopped_until=NOW + timedelta(hours=8)))
        await session.commit()
    seen = serve(monkeypatch, {CAREERS.format(n=1): (200, BARE_PAGE)})
    assert await browser_code.code_once(OWNER, CODE, NOW) is False
    got = await next_item(WORKER, NOW)
    assert got.get("item", {}).get("kind") != "read", "no session is given it"
    assert await _attempts_of() == [] and seen == []
    row = (await items(kind="read"))[0]
    assert (row.state, row.tries) == ("waiting", 0)
    async with db.session_factory()() as session:
        later = await takeable.ask(session, takeable.Taker.code(OWNER), NOW + timedelta(hours=9))
    assert [r.id for r, _ in later] == [row.id], "offered again when the rest has ended"


async def _failed_read(at: datetime, note: str) -> BrowserItem:
    """A session takes the one read item at `at` and hands it back unreadable with `note`."""
    got = await next_item(WORKER, at)
    assert got["item"]["kind"] == "read", got
    await hand_back(WORKER, got["item"]["item_id"], "unreadable", now=at + timedelta(seconds=30), note=note)
    return (await items(kind="read"))[0]


async def _later_day_of(at: datetime) -> datetime:
    from app.jobsearch.profile import store as profile_store
    from app.jobsearch.work import hours

    async with db.session_factory()() as session:
        settings = (await profile_store.current(session, OWNER)).settings
    return hours.later_day_tick(settings, "read_browser", at)


async def test_an_item_that_fails_the_same_way_twice_in_a_day_waits_for_a_later_day_and_uses_no_try(js):
    """Old: the second 'unreadable' with the same words came back after the retry wait and counted another try (one
    item was tried every ~17 minutes for two hours with the same answer). New: the second identical failure of one
    owner's calendar day waits for the first ticked hour of a later day and uses no try (the owner, 2026-11-24; the
    grid, PRD 25.10: one night is one calendar day). The owner's retry wait is one hour here, so the second failure
    falls in the same day."""
    from tests.support import save_settings

    await browser_world(extra_sites=False)
    await save_settings(OWNER, unreadable_retry_hours=1)
    await _sourced(1)
    first = await _failed_read(NOW, "only a preview shows")
    assert (first.state, first.tries) == ("waiting", 1)
    again = aware(first.next_at)
    second = await _failed_read(again, "only a preview shows")
    assert (second.state, second.tries) == ("waiting", 1), "the second identical failure used no try"
    assert aware(second.next_at) == await _later_day_of(again + timedelta(seconds=30))
    assert len(await _attempts_of()) == 2, "tried twice, and not a third time that night"
    async with db.session_factory()() as session:
        taker = takeable.Taker.session(OWNER, bp.WORKER)
        asked = aware(second.next_at) - timedelta(hours=1)  # an hour before the day's tick, nothing is free to lease
        before = [r.id for r, at in await takeable.ask(session, taker, asked) if at <= asked and r.id == second.id]
        after = [r.id for r, at in await takeable.ask(session, taker, aware(second.next_at))
                 if at <= aware(second.next_at) and r.id == second.id]
    assert before == [] and after == [second.id]


async def test_a_different_failure_the_second_time_is_retried_as_before(js):
    """A second failure of a night with other words, or another outcome, counts a try and waits the retry hours, as it
    always did."""
    from app.jobsearch.profile import store as profile_store
    from tests.support import save_settings

    await browser_world(extra_sites=False)
    await save_settings(OWNER, unreadable_retry_hours=1)
    await _sourced(1)
    first = await _failed_read(NOW, "only a preview shows")
    again = aware(first.next_at)
    second = await _failed_read(again, "a sign-in wall covers the text")
    assert (second.state, second.tries) == ("waiting", 2)
    async with db.session_factory()() as session:
        settings = (await profile_store.current(session, OWNER)).settings
    assert aware(second.next_at) == again + timedelta(seconds=30) + timedelta(hours=settings.unreadable_retry_hours)


async def test_an_item_that_times_out_twice_in_a_day_waits_for_a_later_day_and_uses_no_try(js):
    """The same rule for a time out (the session's item ran past its box): the second one of a day uses no try."""
    from tests.support import save_settings

    await browser_world(extra_sites=False)
    await save_settings(OWNER, unreadable_retry_hours=1)
    await _role(1)
    await next_item(WORKER, NOW)
    await _heartbeat(WORKER, NOW + timedelta(minutes=6))
    first = (await items(kind="source"))[0]
    assert (first.state, first.tries) == ("waiting", 1)
    when = aware(first.next_at) + timedelta(minutes=1)
    await next_item(WORKER_B, when)
    await _heartbeat(WORKER_B, when + timedelta(minutes=6))
    second = (await items(kind="source"))[0]
    assert (second.state, second.tries) == ("waiting", 1), "the second time out of the day used no try"
    assert aware(second.next_at) == await _later_day_of(when + timedelta(minutes=6))


# --- a job system's posting waits for code; a session is never handed it (PRD 28.5c, found 2026-11-25 night) ----------

_REAL_OPEN_PAGE = browser_code.open_page


async def test_a_read_of_a_code_read_job_system_is_never_offered_to_a_session_even_after_a_pass_on(js, monkeypatch):
    """Old: an item code had passed on (`code_at` set) was offered to a session, which waited out the job system's page
    lease and ran out its time box. New: only the code-first worker is offered it, tried again with `code_at` set."""
    await browser_world(extra_sites=False)
    await _sourced(1)
    link = CAREERS.format(n=1)
    _a_job_system_reading(monkeypatch, link, None)  # the link is a code-read job system's posting
    async with db.session_factory()() as session:
        await bq.refresh(session, OWNER, NOW)
        await session.commit()
    (queued,) = await items(kind="read")
    async with db.session_factory()() as session:
        row = await session.get(BrowserItem, queued.id)
        row.code_at = NOW  # code once passed it on
        await session.commit()
    async with db.session_factory()() as session:
        for_sessions = [r.id for r, _ in await takeable.ask(
            session, takeable.Taker.session(OWNER, bp.WORKER, owners_only=False), NOW) if r.id == row.id]
        for_code = [r.id for r, _ in await takeable.ask(session, takeable.Taker.code(OWNER), NOW) if r.id == row.id]
    assert for_sessions == [], "no session is handed a job system's posting that code reads"
    assert for_code == [row.id], "code tries it again"


async def test_a_read_of_a_job_system_no_reader_of_ours_reads_is_still_offered_to_a_session_after_a_pass_on(
        js, monkeypatch):
    await browser_world(extra_sites=False)
    await _sourced(1)
    link = CAREERS.format(n=1)
    _a_job_system_reading(monkeypatch, link, None, by_code=False)
    async with db.session_factory()() as session:
        await bq.refresh(session, OWNER, NOW)
        await session.commit()
    (queued,) = await items(kind="read")
    async with db.session_factory()() as session:
        row = await session.get(BrowserItem, queued.id)
        row.code_at = NOW
        await session.commit()
    async with db.session_factory()() as session:
        for_sessions = [r.id for r, _ in await takeable.ask(
            session, takeable.Taker.session(OWNER, bp.WORKER, owners_only=False), NOW) if r.id == row.id]
    assert for_sessions == [row.id]


async def test_a_job_systems_route_refused_by_robots_txt_with_no_browser_waits_for_code_not_a_session(
        js, monkeypatch, no_browser):
    """Old: the refused route fell out of the chain to `code_pass_on`, and a session was handed the posting (36
    items of a job system on the night of 2026-11-25). New: no pass on; the item waits for code with no try used."""
    await browser_world(extra_sites=False)
    await _sourced(1)
    link = CAREERS.format(n=1)
    serve(monkeypatch, {link: (200, BARE_PAGE)})
    _a_job_system_whose_own_route_robots_txt_refuses(monkeypatch, link)  # no page shown: the browser has nothing
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    assert (row.state, row.tries) == ("waiting", 0)
    notes = await _notes_of_the_code_worker()
    assert not any("passed it on" in note for note in notes)
    assert any("robots.txt on api.example.test asks not to read" in note for note in notes)


async def test_a_read_whose_page_load_met_the_job_systems_lease_stays_waiting_with_no_try_and_no_attempt(
        js, monkeypatch, no_browser):
    from app.jobsearch.postings import index as postings

    await browser_world(extra_sites=False)
    await _sourced(1)
    link = CAREERS.format(n=1)
    serve(monkeypatch, {link: (200, BARE_PAGE)})
    _a_job_system_reading(monkeypatch, link, postings.Reading(None, {}, None))
    opened: list[str] = []

    async def lease_held(url: str):
        opened.append(url)
        raise browser_code.LeaseHeld("another site of this job system is being read now")

    monkeypatch.setattr(browser_code, "open_page", lease_held)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    assert opened == [link]
    assert (row.state, row.tries, row.last_result) == ("waiting", 0, None)
    assert row.next_at is not None and aware(row.next_at) > NOW, "it waits, to be asked again later"
    assert await _notes_of_the_code_worker() == [], "no attempt row: nothing was tried, nothing passed on"


async def test_an_item_whose_waits_run_past_the_cap_goes_back_untried_and_the_worker_is_free(js, monkeypatch):
    """Old: the time box stopped its clock for every wait, so a worker slept through a pace planned for a long night
    with its item leased (the lease ran out unheard, its job system's other sites held) and took nothing else; the
    queue made no attempt for 46 and 157 minutes with 2,083 items waiting (2026-11-29). New: a try's waits are capped
    (`CODE_WALL_SECONDS`); past it the item is back untried (no try, no attempt) and the worker answers True."""
    import asyncio

    from app.jobsearch.fetch import time_box
    from app.jobsearch.postings import index as postings

    await browser_world(extra_sites=False)
    await _sourced(1)
    link = CAREERS.format(n=1)
    serve(monkeypatch, {link: (200, BARE_PAGE)})
    _a_job_system_reading(monkeypatch, link, postings.Reading(None, {}, None))

    async def waits_for_its_pace(url: str):
        async with time_box.waiting("the pace of a job system"):
            await asyncio.sleep(3600)

    monkeypatch.setattr(browser_code, "open_page", waits_for_its_pace)
    monkeypatch.setattr(browser_code, "CODE_WALL_SECONDS", 0.05)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    assert (row.state, row.tries, row.last_result) == ("waiting", 0, None)
    assert row.leased_by is None and aware(row.next_at) > NOW, "back in the queue, asked again later"
    assert await _notes_of_the_code_worker() == [], "no attempt row: nothing was tried"


async def test_an_item_sent_back_for_its_waits_holds_its_whole_domain_so_the_worker_does_not_cycle_its_items(
        js, monkeypatch):
    """Old: only the item itself waited after the cap, so with thousands of items of one gated site waiting the two
    workers cycled through them (300 s wait, give back, the next one) and made no attempt. New: the item's domain is
    held for the page-turn wait (`groups.PAGE_TURN_WAIT`) as well, so none of its items is offered until then."""
    import asyncio
    from datetime import timedelta as td

    from app.jobsearch.fetch import groups, time_box
    from app.jobsearch.postings import index as postings

    await browser_world(extra_sites=False)
    await _sourced(1)
    link = CAREERS.format(n=1)
    serve(monkeypatch, {link: (200, BARE_PAGE)})
    _a_job_system_reading(monkeypatch, link, postings.Reading(None, {}, None))
    monkeypatch.setattr(bp, "natural_gap", lambda pace, domain, rng=None: td(seconds=1))

    async def waits_for_its_pace(url: str):
        async with time_box.waiting("the pace of a job system"):
            await asyncio.sleep(3600)

    async def no_turn(*_args, **_kwargs):  # the gap is reserved before a load now (2.47.0, PRD 28.5b)
        return None

    monkeypatch.setattr(browser_code, "_turn", no_turn)
    monkeypatch.setattr(browser_code, "open_page", waits_for_its_pace)
    monkeypatch.setattr(browser_code, "CODE_WALL_SECONDS", 0.05)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    async with db.session_factory()() as session:
        own = await bp._pace(session, OWNER, row.domain)
        group = await bp.group_pace(session, OWNER, row.domain)
        assert aware(own.next_page_at) >= NOW + td(seconds=groups.PAGE_TURN_WAIT) - td(seconds=1)
        assert aware(group.next_page_at) >= NOW + td(seconds=groups.PAGE_TURN_WAIT) - td(seconds=1)


async def test_an_item_that_runs_past_its_box_with_no_long_wait_is_still_timed_out_not_sent_back_untried(
        js, monkeypatch):
    """The cap on waits does not turn real work that ran over into a free pass: the box's timeout is as before."""
    import asyncio

    from app.jobsearch.postings import index as postings

    await browser_world(extra_sites=False)
    await _sourced(1)
    link = CAREERS.format(n=1)
    serve(monkeypatch, {link: (200, BARE_PAGE)})
    _a_job_system_reading(monkeypatch, link, postings.Reading(None, {}, None))

    async def works_too_long(url: str):
        await asyncio.sleep(3600)

    monkeypatch.setattr(browser_code, "open_page", works_too_long)
    monkeypatch.setattr(browser_code, "CODE_SECONDS", 0.05)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    assert await _notes_of_the_code_worker(), "an attempt was recorded: it was tried and ran over"


async def test_a_code_lease_whose_worker_is_in_no_turn_is_given_back_at_once_not_after_ten_minutes(js):
    """Old: a lease nobody renewed held its item, and its job system's other sites, for its whole 10 minutes. New: one
    whose code worker is in no turn is given back a minute after it was taken; one whose worker is in a turn is kept."""
    from app.jobsearch.browser import leases as bl

    await browser_world(extra_sites=False)
    await _sourced(1)
    bp.code_running(OWNER, True)
    sid = bp.CODE + "-t9"
    await in_session(sid, lambda s: bd.code_take(s, OWNER, sid, NOW))
    assert (await items(kind="read"))[0].state == "leased"
    assert await in_session(sid, lambda s: bl.expire(s, OWNER, NOW + timedelta(seconds=30))) == 0, "just taken"
    bp.code_turn(sid, True)
    try:
        assert await in_session(sid, lambda s: bl.expire(s, OWNER, NOW + timedelta(minutes=3))) == 0, "it is working"
    finally:
        bp.code_turn(sid, False)
    assert await in_session(sid, lambda s: bl.expire(s, OWNER, NOW + timedelta(minutes=3))) == 1
    row = (await items(kind="read"))[0]
    assert (row.state, row.leased_by, row.tries) == ("waiting", None, 0)


async def test_the_look_at_the_queue_is_made_again_when_the_database_answers_busy(js, monkeypatch):
    """Old: a Busy from the minute tick's first read failed the whole look ("couldn't look after the browser's queue",
    2026-11-29 05:35) and it waited for the next minute. New: it is made again at once, and raised only when every try
    found the database busy."""
    from app.errors import Busy
    from app.jobsearch.browser import leases as bl

    await browser_world(extra_sites=False)
    monkeypatch.setattr(bq, "WATCH_RETRY_SECONDS", 0.0)
    real = bl.expire
    calls: list[int] = []

    async def busy_once(session, owner, now):
        calls.append(1)
        if len(calls) == 1:
            raise Busy()
        return await real(session, owner, now)

    monkeypatch.setattr(bl, "expire", busy_once)
    await in_session(WORKER, lambda s: bq.watch(s, OWNER, NOW))
    assert len(calls) == 2

    calls.clear()

    async def always_busy(session, owner, now):
        calls.append(1)
        raise Busy()

    monkeypatch.setattr(bl, "expire", always_busy)
    with pytest.raises(Busy):
        await in_session(WORKER, lambda s: bq.watch(s, OWNER, NOW))
    assert len(calls) == bq.WATCH_TRIES


async def test_a_page_load_that_met_the_lease_is_the_leases_not_a_browsers_failure(js, monkeypatch):
    from app.jobsearch.fetch import groups

    class Held:
        async def __aenter__(self):
            raise groups.TurnTimeUp("the turn of a site of system:x did not come in time")

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(groups, "page_turn_lease", lambda host: Held())
    with pytest.raises(browser_code.LeaseHeld):
        await _REAL_OPEN_PAGE(CAREERS.format(n=1))


async def test_a_session_refused_for_the_lease_is_told_to_hand_the_item_back_at_once_as_no_try():
    from app.jobsearch.browser import handback, session_tools

    reply = session_tools.lease_held_reply()
    assert reply["ok"] is False
    assert "wait" not in reply["how_to_fix"].lower() and "try once more" not in reply["how_to_fix"].lower()
    note = reply["how_to_fix"].split("note: ", 1)[1].strip().strip('"')
    assert handback._NO_TAB.search(note), "that note is read as a page never opened: no try used"


async def _an_unsourced_role_on_a_code_read_job_system(monkeypatch) -> uuid.UUID:
    await browser_world(extra_sites=False)
    link = CAREERS.format(n=1)
    _a_job_system_reading(monkeypatch, link, None)  # the link is a code-read job system's posting
    await _role(1, url=link, board_url=None, description=None)
    async with db.session_factory()() as session:
        await bq.refresh(session, OWNER, NOW)
        await session.commit()
    (queued,) = await items(kind="source")
    return queued.id


async def test_a_source_of_a_code_read_job_systems_posting_is_never_offered_to_a_session_even_after_a_pass_on(
        js, monkeypatch):
    """Old: only a `read` was kept from sessions (`code_owns`); a `source` that code had passed on (`code_at` set)
    was handed to a session, which waited out the job system's page lease. New: only the code-first worker is offered
    it."""
    item_id = await _an_unsourced_role_on_a_code_read_job_system(monkeypatch)
    async with db.session_factory()() as session:
        row = await session.get(BrowserItem, item_id)
        row.code_at = NOW  # code once passed it on
        await session.commit()
    async with db.session_factory()() as session:
        for_sessions = [r.id for r, _ in await takeable.ask(
            session, takeable.Taker.session(OWNER, bp.WORKER, owners_only=False), NOW) if r.id == item_id]
        for_code = [r.id for r, _ in await takeable.ask(session, takeable.Taker.code(OWNER), NOW) if r.id == item_id]
    assert for_sessions == [], "no session is handed a job system's posting that code reads"
    assert for_code == [item_id], "code tries it again"


async def test_an_old_open_source_of_a_code_read_job_systems_posting_is_taken_by_code_not_a_session(js, monkeypatch):
    """An item made before the rule and still open (never tried by code) is offered to the code-first worker alone."""
    item_id = await _an_unsourced_role_on_a_code_read_job_system(monkeypatch)
    async with db.session_factory()() as session:
        for_sessions = [r.id for r, _ in await takeable.ask(
            session, takeable.Taker.session(OWNER, bp.WORKER, owners_only=False), NOW) if r.id == item_id]
        for_code = [r.id for r, _ in await takeable.ask(session, takeable.Taker.code(OWNER), NOW) if r.id == item_id]
    assert for_sessions == []
    assert for_code == [item_id]


# --- a job system whose feed rests is read on its posting pages (release 2.39.0, lane H, the owner, 2026-11-28) ---

REST = "rested until the next off hours"


def _a_job_system_read_on_its_page_when_its_feed_rests(monkeypatch, link: str, system: str = "a-system") -> list[str]:
    """The link is a job system's posting; the list returned holds every ask of its own route."""
    from types import SimpleNamespace

    from app.jobsearch.postings import index as postings

    real = browser_code.ats.parse
    stub = SimpleNamespace(read=object(), reader=SimpleNamespace(), system=system,
                           board=None)
    monkeypatch.setattr(browser_code.ats, "parse", lambda url: stub if url == link else real(url))
    asked: list[str] = []

    async def feed(_fetch, asked_link):
        asked.append(asked_link)
        return postings.Reading(None, {}, None, None, None, f"the system is {REST}")

    monkeypatch.setattr(postings, "read_link", feed)
    return asked


def _the_host_rests(monkeypatch, why: str = REST) -> datetime:
    from app.jobsearch.fetch import host_stops

    ends = NOW + timedelta(hours=8)
    monkeypatch.setattr(host_stops, "_stopped", {"careers.northwind1.test": why})
    monkeypatch.setattr(host_stops, "_ends", {"careers.northwind1.test": ends})
    return ends


@pytest.mark.parametrize("system", ["a-system", "another-system"])
async def test_a_description_of_a_job_system_whose_feed_rests_is_read_on_its_page_with_no_feed_ask(
        js, monkeypatch, no_browser, system):
    """Old (PRD 28.5c, 2.26.5): a rest of the job system held its descriptions, which waited for the next off hours. New
    (the owner, 2026-11-28, "yes", then "yes, every job system"): the description is read on the posting's page in
    the page browser, and the rested feed is not asked."""
    await browser_world(extra_sites=False)
    role_id = await _sourced(1)
    link = CAREERS.format(n=1)
    _the_host_rests(monkeypatch)
    serve(monkeypatch, {link: (200, BARE_PAGE)})
    asked = _a_job_system_read_on_its_page_when_its_feed_rests(monkeypatch, link, system)
    no_browser.shown[link] = browser_code.Page(link, 200, posting_page())
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    assert asked == [], "the rested feed was not asked"
    assert no_browser.asked == [link], "the posting's page was read"
    assert "Five years of programs experience" in ((await _get(Opportunity, role_id)).description or "")


async def test_a_rest_of_the_feed_found_by_the_read_itself_falls_to_the_page(js, monkeypatch, no_browser):
    """The feed answers its rest during the read (nothing rested when the item was leased): the page is read."""
    await browser_world(extra_sites=False)
    role_id = await _sourced(1)
    link = CAREERS.format(n=1)
    serve(monkeypatch, {link: (200, BARE_PAGE)})
    asked = _a_job_system_read_on_its_page_when_its_feed_rests(monkeypatch, link)
    no_browser.shown[link] = browser_code.Page(link, 200, posting_page())
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    assert asked == [link] and no_browser.asked == [link]
    assert "Five years of programs experience" in ((await _get(Opportunity, role_id)).description or "")


async def test_a_refusal_holding_a_job_system_is_not_read_around(js, monkeypatch, no_browser):
    """Only a rest opens the page: a stop that a refusal made still holds the item untried, whatever the job system."""
    await browser_world(extra_sites=False)
    await _sourced(1)
    link = CAREERS.format(n=1)
    ends = _the_host_rests(monkeypatch, "the site refused the app (a bot check)")
    serve(monkeypatch, {link: (200, BARE_PAGE)})
    asked = _a_job_system_read_on_its_page_when_its_feed_rests(monkeypatch, link)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    assert (row.state, row.tries) == ("waiting", 0) and aware(row.next_at) == ends
    assert no_browser.asked == [] and asked == []


async def test_the_page_of_a_rested_system_that_refuses_keeps_no_text(js, monkeypatch, no_browser):
    """The page read changes no refusal rule: a bot check on the page is the page's refusal, and no text is kept."""
    await browser_world(extra_sites=False)
    role_id = await _sourced(1)
    link = CAREERS.format(n=1)
    _the_host_rests(monkeypatch)
    serve(monkeypatch, {link: (200, BARE_PAGE)})
    _a_job_system_read_on_its_page_when_its_feed_rests(monkeypatch, link)
    no_browser.shown[link] = browser_code.Page(link, 403, "", check=True)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    assert no_browser.asked == [link]
    assert not (await _get(Opportunity, role_id)).description


async def _offered_to_code(at: datetime) -> list:
    async with db.session_factory()() as session:
        return [r for r, _ in await takeable.ask(session, takeable.Taker.code(OWNER), at)]


async def test_a_rested_job_systems_description_is_offered_to_the_code_worker_and_a_refusal_is_not(
        js, monkeypatch, no_browser):
    """Old: a read on a rested job system's host was offered to nobody until the rest ended. New: the code worker is
    offered it when only a rest holds it, whatever the job system; a refusal still holds it."""
    await browser_world(extra_sites=False)
    await _sourced(1)
    link = CAREERS.format(n=1)
    _a_job_system_read_on_its_page_when_its_feed_rests(monkeypatch, link)
    await next_item(WORKER, NOW)  # the queue is made
    async with db.session_factory()() as session:
        session.add(BrowserDomain(owner=OWNER, domain="careers.northwind1.test", blocks=0, stopped_at=NOW,
                                  stopped_for=REST, stopped_until=NOW + timedelta(hours=8)))
        await session.commit()
    assert [r.kind for r in await _offered_to_code(NOW)] == ["read"]
    async with db.session_factory()() as session:
        for domain in (await session.scalars(select(BrowserDomain))).all():
            domain.stopped_for = "the site refused the app (a bot check)"
        await session.commit()
    assert await _offered_to_code(NOW) == [], "a refusal still holds it"


def test_holding_whys_gives_the_reason_of_every_stop_that_holds_a_host(monkeypatch):
    from app.jobsearch.fetch import host_stops

    monkeypatch.setattr(host_stops, "_stopped", {"careers.northwind1.test": REST})
    monkeypatch.setattr(host_stops, "_ends", {"careers.northwind1.test": NOW + timedelta(hours=1)})
    assert host_stops.holding_whys("https://careers.northwind1.test/job/1", NOW) == [REST]
    assert host_stops.holding_whys("https://careers.northwind1.test/job/1", NOW + timedelta(hours=2)) == []
    assert host_stops.holding_whys("https://other.example.test/job/1", NOW) == []


async def test_two_job_systems_rested_descriptions_are_both_offered_to_the_code_worker(js, monkeypatch, no_browser):
    """Old (2.39.0): only the one job system whose runbook carried a flag was offered while it rested. New (the owner,
    2026-11-28, "yes, every job system"): two different job systems' descriptions, each rested, are both offered."""
    await browser_world(extra_sites=False)
    links = [CAREERS.format(n=1), CAREERS.format(n=2)]
    for n, link in enumerate(links, start=1):
        await _role(n, url=link, board_url=f"https://www.{ONE}/jobs/view/{1000 + n}", source_url=link,
                    source_kind="employer", sourced_at=NOW, analysis_state=analysis.NO_TEXT)
    for n, link in enumerate(links, start=1):
        _a_job_system_read_on_its_page_when_its_feed_rests(monkeypatch, link, f"system-{n}")
    await next_item(WORKER, NOW)  # the queue is made
    async with db.session_factory()() as session:
        for link in links:
            session.add(BrowserDomain(owner=OWNER, domain=br.host_of(link), blocks=0, stopped_at=NOW,
                                      stopped_for=REST, stopped_until=NOW + timedelta(hours=8)))
        await session.commit()
    assert sorted(r.link for r in await _offered_to_code(NOW)) == sorted(links)


async def test_a_posting_closed_to_automated_readers_ends_stuck_with_its_reason_and_its_role_is_kept(
        js, monkeypatch, no_browser):
    """The item ends with the owner's words (2.40.0, 5 A) and is not tried again; the role in Followup needed is not
    closed as noise for it."""
    from app.jobsearch.postings import noise

    await browser_world(extra_sites=False)
    role_id = await _role(1, url=CAREERS.format(n=1), source_url=CAREERS.format(n=1), source_kind="employer",
                          sourced_at=NOW, status="followup_needed", analysis_state=analysis.NO_TEXT)

    async def closed(_job, _hosts, _turn):
        return {"result": bp.UNREADABLE, "final": True, "note": noise.FEED_CLOSED_NOTE}

    monkeypatch.setattr(browser_code, "read_by_code", closed)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    assert row.state == "stuck" and row.last_note == noise.FEED_CLOSED_NOTE
    role = await _get(Opportunity, role_id)
    assert role.status == "followup_needed" and role.ended_reason is None
    assert role.browser_note == noise.FEED_CLOSED_NOTE


# --- a posting's own title with a tag of its own (2026-11-29: four high scores unreadable) ---


@pytest.mark.parametrize("role_title, page_title", [
    ("Risk Analyst", "Risk Analyst (US Field)"),  # a bracket the role's title leaves out
    ("Risk Analyst", "Risk Analyst (m/f/d)"),
    ("Operations Enablement Manager", "Operations Enablement Manager - Pharmacy"),  # a tag after a dash
    ("Principal, Workforce Innovation & People AI", "Principal, Workforce Innovation"),  # a title the page cuts short
])
def test_a_postings_embedded_title_with_a_tag_of_its_own_is_still_the_roles_posting(role_title, page_title):
    """Found when four postings of a job system came back unreadable: their own pages (read in the page browser at the
    posting's own address) carried the whole description, but the JobPosting's title had a tag the role's title had not
    (or the other way round), and the read took the page for another job's."""
    job = browser_code.Job("i", "read", CAREERS.format(n=1), "northwind1.test", role_title, False)
    got = browser_code._from_page(posting_page(title=page_title), job)
    assert got is not None and "Five years of programs experience" in got["text"]


def test_a_postings_embedded_title_of_another_job_is_still_not_the_roles_posting():
    job = browser_code.Job("i", "read", CAREERS.format(n=1), "northwind1.test", "Risk Analyst", False)
    assert browser_code._from_page(posting_page(title="Head Chef"), job) is None
    assert browser_code._from_page(posting_page(title="Senior Risk Manager"), job) is None


async def test_a_page_that_says_its_posting_is_closed_is_gone_with_its_reason_not_unreadable(no_browser):
    """A posting's own page that shows no description but says the job is no longer available is closed, with the
    words the page used, and is not tried again as an unreadable page."""
    link = CAREERS.format(n=1)
    closed = ("<html><head><title>Careers</title></head><body><main><h1>Programs Director 1</h1>"
              "<p>The job you are looking for is no longer available.</p></main></body></html>")
    shows(no_browser, {link: (200, closed)})
    job = browser_code.Job("i", "read", link, "northwind1.test", "Programs Director 1", False)
    got = await browser_code._read_page(job, link)
    assert got is not None and got["result"] == bp.GONE and "no longer" in got["note"]


async def test_a_page_with_no_text_and_no_closed_words_stays_unreadable_and_says_what_it_held(no_browser):
    link = CAREERS.format(n=1)
    shows(no_browser, {link: (200, BARE_PAGE)})
    job = browser_code.Job("i", "read", link, "northwind1.test", "Programs Director 1", False)
    assert await browser_code._read_page(job, link) is None
    assert job.page_note == ("the page in the app's browser showed no whole text of the posting: "
                             "no JobPosting description, no main text, no title heading matched")


async def test_a_page_over_the_text_limit_names_that_check_in_its_note():
    """Old: the generic note. New: the failed check is named (page text over `HTML_TEXT_MAX`)."""
    job = browser_code.Job("i", "read", "https://x.test/1", "x.test", "Programs Director 1", False)
    big = "<html><body><main><h1>Programs Director 1</h1>" + "<p>word</p>" * 40_000 + "</main></body></html>"
    note = browser_code._no_text_note(big, job)
    assert "no JobPosting description" in note and "over 200000 characters" in note
    assert "no title heading matched" not in note


async def test_a_page_whose_posting_is_titled_as_another_job_says_so_in_its_note(no_browser):
    link = CAREERS.format(n=1)
    shows(no_browser, {link: (200, posting_page(title="Head Chef"))})
    job = browser_code.Job("i", "read", link, "northwind1.test", "Programs Director 1", False)
    assert await browser_code._read_page(job, link) is None
    assert "Head Chef" in job.page_note and "Programs Director 1" in job.page_note


# --- a refused hand-back is not handed out again at once; no Followup read goes to a session (PRD 32.6, 28.5c) ------

async def test_a_long_note_is_clipped_so_the_hand_back_is_taken_and_the_item_is_not_passed_on(
        js, monkeypatch, no_browser):
    """Old (found 2026-11-30: one item handed out 204 times): the note built for a read on a code-read job system joined
    the job system's refusal and the page's note and ran past the 300 characters the hand-back takes, so it was
    refused and the item passed on, again and again. New: the note is clipped to what the hand-back takes."""
    from app.jobsearch.postings import index as postings

    await browser_world(extra_sites=False)
    await _sourced(1)
    link = CAREERS.format(n=1)
    serve(monkeypatch, {link: (200, BARE_PAGE)})
    long_why = "robots.txt on api.example.test asks not to read " + "/v1/postings/long-path" * 14
    _a_job_system_reading(monkeypatch, link, postings.Reading(None, {}, None, None, long_why))
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    notes = await _notes_of_the_code_worker()
    assert notes and not any("passed it on" in note for note in notes), notes
    assert (await items(kind="read"))[0].state == "waiting"


async def test_any_long_note_of_a_read_is_trimmed_so_the_hand_back_is_taken(js, monkeypatch, no_browser):
    """Old: only some notes were clipped; a page's own long closed-words note was refused for length and the item
    handed out again. New: the note is fitted at the hand-back, whatever built it."""
    await browser_world(extra_sites=False)
    await _sourced(1)
    link = CAREERS.format(n=1)
    serve(monkeypatch, {link: (200, BARE_PAGE)})
    long_note = "The listing says: " + "no longer accepting applications " * 20

    async def read(job, hosts, turn):
        return {"result": bp.GONE, "url": link, "note": long_note}

    monkeypatch.setattr(browser_code, "read_by_code", read)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    assert row.state != "waiting"
    notes = await _notes_of_the_code_worker()
    assert not any("passed it on" in note or "refused" in note for note in notes), notes


async def test_a_refused_hand_back_of_a_code_owned_item_waits_an_hour_and_is_not_offered_again(
        js, monkeypatch, no_browser):
    """Old: a refused hand-back put the item straight back (no wait), and the code worker took it again at the next
    page gap. New: it waits an hour (`code_hold`), no try used."""
    from app.jobsearch.postings import index as postings

    await browser_world(extra_sites=False)
    await _sourced(1)
    link = CAREERS.format(n=1)
    serve(monkeypatch, {link: (200, BARE_PAGE)})
    _a_job_system_reading(monkeypatch, link, postings.Reading(None, {}, None))

    async def refuse(*_a, **_k):
        raise browser_code.br.BrowserError("note: too short")

    monkeypatch.setattr(browser_code.browser_handback, "hand_back", refuse)
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    assert row.state == "waiting" and row.tries == 0
    assert row.next_at is not None and row.next_at >= NOW + timedelta(hours=1)
    async with db.session_factory()() as session:
        offered = [r.id for r, _ in await takeable.ask(session, takeable.Taker.code(OWNER), NOW + timedelta(minutes=5))
                   if r.id == row.id]
    assert offered == []


# --- a bot check that cleared by itself leaves no refusal status (CLAUDE.md 2026-11-20; PRD 28.5c, 28.20) -----------


def _Went(status, check):  # a real `Navigated`, so the code under test reads `settled_status` as it does live
    from app.jobsearch.browser.camoufox import Navigated

    return Navigated(status=status, url="", check=check)


class _TabDriver:
    def __init__(self, went, html):
        self.went, self.html = went, html

    async def navigate(self, tab, url):
        return self.went

    async def evaluate(self, tab, script):
        return self.html if "outerHTML" in script else 5000

    async def scroll(self, tab, fraction, rng):
        return True


class _Shared:
    def __init__(self, driver):
        self.driver = driver

    def tab(self, name):
        import contextlib

        @contextlib.asynccontextmanager
        async def tab():
            yield self.driver, object()

        return tab()


class _Natural:
    @staticmethod
    def dwell_steps(rng, profile=None):
        return []


def _camoufox(driver):
    import contextlib
    import types

    return types.SimpleNamespace(
        CLEARED="cleared", STAYS="stays", shared=lambda: _Shared(driver),
        running=lambda tab, what: contextlib.nullcontext(),
    )


async def _tab_page(monkeypatch, status, check, html="<html>a real posting</html>"):
    async def no_sleep(seconds):
        return None

    monkeypatch.setattr(browser_code, "sleep", no_sleep)
    cf = _camoufox(_TabDriver(_Went(status, check), html))
    return await browser_code._in_tab("https://careers.example.test/jobs/1", cf, _Natural)


@pytest.mark.parametrize("status", [401, 403, 429])
async def test_a_cleared_bot_check_leaves_no_refusal_status(monkeypatch, status):
    page = await _tab_page(monkeypatch, status, "cleared")
    assert page.status == 0 and page.check is False
    assert polite.posting_gone(page.url, page.status, page.html) is None


async def test_a_cleared_page_that_is_really_a_404_is_still_judged_by_its_status(monkeypatch):
    page = await _tab_page(monkeypatch, 404, "cleared")
    assert page.status == 404


async def test_a_bot_check_that_stays_keeps_its_refusal(monkeypatch):
    page = await _tab_page(monkeypatch, 429, "stays")
    assert (page.status, page.check) == (429, True)


# --- the place at the top of a posting's page (the owner, 2026-12-02; PRD 28.5b neighbour) --------------------------

#: Remote in the United States only; hybrid and in person only in an invented town.
PLACE_GATES = {"location": {"remote": {"on": True, "locations": ["United States"]},
                            "hybrid": {"on": True, "locations": ["Oakfield, OH"]},
                            "in_person": {"on": True, "locations": ["Oakfield, OH"]}}}


def _page_in(country: str, region: str | None = None, city: str = "Budapest", **kept) -> str:
    where = {"@type": "Place", "address": {"addressLocality": city, "addressCountry": country,
                                           **({"addressRegion": region} if region else {})}}
    ld = {"@context": "https://schema.org", "@type": "JobPosting", "title": "Programs Director 1",
          "hiringOrganization": {"@type": "Organization", "name": "Initech 1"}, "description": DESCRIPTION,
          "jobLocation": where}
    return (f'<html><head><script type="application/ld+json">{json.dumps(ld)}</script></head>'
            f"<body><h1>Programs Director 1</h1></body></html>")


@pytest.fixture
def top_of_page_seen(no_browser, monkeypatch):
    """The page browser reads the top of the page as `_in_tab` does: through the screen the code worker sets."""
    from app.jobsearch.browser import top_of_page

    screens: list = []

    class Driver:
        def __init__(self, page):
            self.page = page

        async def evaluate(self, tab, script):
            import re

            blocks = re.findall(r"<script[^>]*ld\+json[^>]*>.*?</script>", self.page, re.DOTALL)
            return {"ld": blocks, "head": ""}

    async def open_page(url: str) -> browser_code.Page:
        no_browser.asked.append(url)
        shown = no_browser.shown[url]
        screen = browser_code._place_screen.get()
        screens.append(screen)
        out = await top_of_page.read(Driver(shown.html), object(), screen) if screen is not None else None
        return browser_code.Page(shown.url, shown.status, shown.html, place_out=out)

    monkeypatch.setattr(browser_code, "open_page", open_page)
    return screens


async def _owner_gates(gates: dict = PLACE_GATES):
    from tests.support import PROFILE, load_profile

    async with db.session_factory()() as session:
        await load_profile(session, OWNER, gates=gates, settings=PROFILE["settings"])
        await session.commit()


async def test_a_page_whose_place_is_a_clear_mismatch_gates_the_role_out_and_is_kept(
        js, monkeypatch, no_browser, top_of_page_seen):
    """New (PRD 28.5b neighbour, 30.3a): the place at the top of the page ends the read: Gated out with the gate's own
    reason, kept, the item done, and no text taken."""
    await browser_world(extra_sites=False)
    await _owner_gates()
    role_id = await _sourced(1)
    shows(no_browser, {CAREERS.format(n=1): (200, _page_in("Hungary"))})
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    role = await _get(Opportunity, role_id)
    assert role.status == "gated_out" and role.location == "Budapest, Hungary" and not role.description
    assert "Budapest, Hungary" in (role.screened_out_reason or "") and role.screened_out_by == "location"
    row = (await items(kind="read"))[0]
    assert (row.state, row.last_result, row.leased_by) == ("done", "place_out", None)
    assert "Budapest, Hungary" in (row.last_note or "")


async def test_a_page_in_the_owners_town_is_read_as_before(js, monkeypatch, no_browser, top_of_page_seen):
    await browser_world(extra_sites=False)
    await _owner_gates()
    role_id = await _sourced(1)
    shows(no_browser, {CAREERS.format(n=1): (200, _page_in("United States", "OH", "Oakfield"))})
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    assert (row.state, row.last_result) == ("done", "text")
    role = await _get(Opportunity, role_id)
    assert role.status != "gated_out" and "Five years of programs experience" in (role.description or "")


async def test_with_no_place_rule_no_page_is_asked_for_its_place(js, monkeypatch, no_browser, top_of_page_seen):
    await browser_world(extra_sites=False)
    await _owner_gates({})
    await _sourced(1)
    shows(no_browser, {CAREERS.format(n=1): (200, _page_in("Hungary"))})
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    assert top_of_page_seen == [None]
    assert (await items(kind="read"))[0].last_result == "text"


async def test_a_session_can_never_hand_back_a_place_out_and_the_door_does_not_offer_it(js, no_browser):
    from app.jobsearch.browser import top_of_page

    await browser_world(extra_sites=False)
    await _sourced(1)
    assert top_of_page.PLACE_OUT not in bp.RESULTS[bp.READ]
    got = await next_item(WORKER, NOW)
    assert top_of_page.PLACE_OUT not in got["item"]["results"]
    with pytest.raises(br.BrowserError):
        await hand_back(WORKER, got["item"]["item_id"], top_of_page.PLACE_OUT, now=NOW, note="Budapest")


async def test_a_role_the_gates_do_not_stop_on_the_pages_place_is_a_try_that_found_nothing(
        js, monkeypatch, no_browser, top_of_page_seen):
    """The role's own place stands (`keep_facts`) and passes the gate: nothing is closed, the tries bound the read."""
    await browser_world(extra_sites=False)
    await _owner_gates()
    link = CAREERS.format(n=1)
    role_id = await _role(1, url=link, board_url=f"https://www.{ONE}/jobs/view/1001", source_url=link,
                          source_kind="employer", sourced_at=NOW, analysis_state=analysis.NO_TEXT,
                          location="Oakfield, OH")
    shows(no_browser, {link: (200, _page_in("Hungary"))})
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    assert (row.state, row.tries) == ("waiting", 1)
    assert (await _get(Opportunity, role_id)).status != "gated_out"


async def test_an_item_leased_before_its_host_was_stopped_for_good_is_held_untried_to_a_later_days_first_ticked_hour(
        js, monkeypatch, no_browser):
    """R-REF-21: a stop for good has no end (`_ends` holds none), so the item that met it goes back untried (no try, no
    attempt, no fetch) to the first ticked hour of a later calendar day of its own mission's grid."""
    from app.jobsearch.fetch import host_stops
    from app.jobsearch.profile import store as profile_store
    from app.jobsearch.work import hours

    await browser_world(extra_sites=False)
    await _sourced(1)
    link = CAREERS.format(n=1)
    monkeypatch.setattr(host_stops, "_stopped", {"careers.northwind1.test": "the site refused the app twice"})
    monkeypatch.setattr(host_stops, "_ends", {})
    seen = serve(monkeypatch, {link: (200, BARE_PAGE)})
    assert await browser_code.code_once(OWNER, CODE, NOW) is True
    row = (await items(kind="read"))[0]
    assert (row.state, row.tries, row.leased_by) == ("waiting", 0, None)
    async with db.session_factory()() as session:
        settings = (await profile_store.current(session, OWNER)).settings
    assert aware(row.next_at) == hours.later_day_tick(settings, takeable.grid_of_item(bool(row.code_only)), NOW)
    assert await _attempts_of() == [], "no attempt row: nothing was tried"
    assert seen == [] and no_browser.asked == [], "nothing was fetched and no page was opened"


def test_the_code_workers_work_box_is_120_seconds():
    """R-BRD-15: the default box for a named read; a saved-search read may use a larger one."""
    assert browser_code.CODE_SECONDS == 120.0
