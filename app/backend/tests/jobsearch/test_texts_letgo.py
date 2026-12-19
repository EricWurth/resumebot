"""A posting whose plain read gave no text twice in a row, for a reason that means the page holds no posting
(`no_page_data`, `gone`), is left out of the owed texts for 14 days, then tried again; a read that gave text, or a
refusal or timeout, keeps today's three-day retry (docs/PRD.md 39.6; the owner, 2026-12-09). Everything is made up."""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import adapters
from app.jobsearch.fetch.polite import Fetcher
from app.jobsearch.models import JobPosting
from app.jobsearch.postings import index as postings
from app.jobsearch.postings import list_text
from tests.jobsearch.test_descriptions import OWNER, _acme, _post
from tests.jobsearch.text_layers import enter_texts
from tests.support import EXAMPLE_SYSTEM

T0 = datetime.now(UTC)
THREE = timedelta(days=postings.DETAIL_RETRY_DAYS)
FOURTEEN = timedelta(days=14)


@dataclass
class Page:
    """A job system whose pages answer as `answers` says: a status for an error, or None for a page with no data."""

    status: int | None = None
    text: str | None = None
    asked: list[str] = field(default_factory=list)

    async def read(self, fetch, board):
        return None

    async def detail(self, fetch, board, posting):
        self.asked.append(posting["ext_id"])
        if self.text:
            return {"text": self.text}
        raise adapters.AdapterError("no posting data", self.status)


@pytest.fixture
def page(monkeypatch):
    reader = Page()
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: reader})
    monkeypatch.setattr(list_text, "carries", lambda system: False)
    return reader


def _fetch() -> Fetcher:
    return Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(404))), per_host_seconds=0)


async def _try(session, posting, at):
    return (await postings.fill_details_told(session, _fetch(), [posting], at)).filled


async def _made(session):
    acme = await _acme(session)
    posting = _post(acme.id, "p1")
    session.add(posting)
    await session.flush()
    await enter_texts(session)
    return posting


async def test_two_no_page_data_tries_leave_the_posting_out_for_fourteen_days(js, page):
    async with db.session_factory()() as session:
        posting = await _made(session)
        await _try(session, posting, T0)
        await _try(session, posting, T0 + THREE + timedelta(hours=1))
        second = T0 + THREE + timedelta(hours=1)
        assert "p1" not in {p.ext_id for p in (await session.scalars(
            select(JobPosting).where(*postings.needing_text(posting.owner, second + THREE + timedelta(days=1))))).all()}
        later = second + FOURTEEN + timedelta(hours=1)
        assert "p1" in {p.ext_id for p in (await session.scalars(
            select(JobPosting).where(*postings.needing_text(posting.owner, later)))).all()}


async def test_one_no_page_data_try_is_retried_after_three_days(js, page):
    async with db.session_factory()() as session:
        posting = await _made(session)
        await _try(session, posting, T0)
        after = T0 + THREE + timedelta(hours=1)
        assert "p1" in {p.ext_id for p in (await session.scalars(
            select(JobPosting).where(*postings.needing_text(posting.owner, after)))).all()}


async def test_two_refused_tries_keep_the_three_day_retry(js, page):
    page.status = 429
    async with db.session_factory()() as session:
        posting = await _made(session)
        await _try(session, posting, T0)
        await _try(session, posting, T0 + THREE + timedelta(hours=1))
        after = T0 + 2 * THREE + timedelta(hours=3)
        assert "p1" in {p.ext_id for p in (await session.scalars(
            select(JobPosting).where(*postings.needing_text(posting.owner, after)))).all()}


async def test_a_try_that_was_refused_between_two_no_data_tries_clears_the_count(js, page):
    async with db.session_factory()() as session:
        posting = await _made(session)
        await _try(session, posting, T0)
        page.status = 429
        await _try(session, posting, T0 + THREE + timedelta(hours=1))
        page.status = None
        second = T0 + 2 * THREE + timedelta(hours=2)
        await _try(session, posting, second)
        after = second + THREE + timedelta(hours=1)
        assert "p1" in {p.ext_id for p in (await session.scalars(
            select(JobPosting).where(*postings.needing_text(posting.owner, after)))).all()}


async def test_a_read_that_gives_text_clears_the_count(js, page):
    async with db.session_factory()() as session:
        posting = await _made(session)
        await _try(session, posting, T0)
        page.text = "The whole posting, with a good many words in it to be a real text. " * 20
        await _try(session, posting, T0 + THREE + timedelta(hours=1))
        assert not getattr(posting, "no_text_reads", 0)



class Broken(Page):
    async def detail(self, fetch, board, posting):
        raise RuntimeError("unforeseen")


async def test_two_unforeseen_failures_do_not_let_the_posting_go(js, monkeypatch):
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: Broken()})
    monkeypatch.setattr(list_text, "carries", lambda system: False)
    async with db.session_factory()() as session:
        posting = await _made(session)
        await _try(session, posting, T0)
        await _try(session, posting, T0 + THREE + timedelta(hours=1))
        after = T0 + 2 * THREE + timedelta(hours=3)
        assert "p1" in {p.ext_id for p in (await session.scalars(
            select(JobPosting).where(*postings.needing_text(posting.owner, after)))).all()}


async def test_the_let_go_note_shows_on_the_role_and_goes_with_a_clear_read(js, page):
    from app.jobsearch.models import Opportunity
    async with db.session_factory()() as session:
        acme = await _acme(session)
        role = Opportunity(owner=OWNER, slug="a-role", company="Acme", title="a role", match_key="acme|a role")
        session.add(role)
        await session.flush()
        posting = _post(acme.id, "p1", opportunity_id=role.id)
        session.add(posting)
        await session.flush()
        await enter_texts(session)
        await _try(session, posting, T0)
        assert not role.browser_note
        await _try(session, posting, T0 + THREE + timedelta(hours=1))
        assert role.browser_note and "no text twice" in role.browser_note
        page.text = "The whole posting, with a good many words in it to be a real text. " * 20
        await _try(session, posting, T0 + 2 * THREE + timedelta(hours=2))
        assert role.browser_note is None


class Down(Page):
    """A job system whose site is down: a status 503 answers, or the connection is closed."""

    def __init__(self, error=None, **kw):
        super().__init__(**kw)
        self.error = error

    async def detail(self, fetch, board, posting):
        self.asked.append(posting["ext_id"])
        if self.error is not None:
            raise self.error
        raise adapters.AdapterError("maintenance", 503)


async def _owed_at(session, posting, when) -> bool:
    return posting.ext_id in {p.ext_id for p in (await session.scalars(
        select(JobPosting).where(*postings.needing_text(posting.owner, when)))).all()}


@pytest.mark.parametrize("error", [None, httpx.ConnectError("closed"), httpx.RemoteProtocolError("closed")])
async def test_a_site_that_is_down_on_two_reads_does_not_let_the_posting_go(js, monkeypatch, error):
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: Down(error)})
    monkeypatch.setattr(list_text, "carries", lambda system: False)
    async with db.session_factory()() as session:
        posting = await _made(session)
        await _try(session, posting, T0)
        await _try(session, posting, T0 + THREE + timedelta(hours=1))
        assert await _owed_at(session, posting, T0 + 2 * THREE + timedelta(hours=3))


class Places(Page):
    places = True


async def test_a_place_read_that_finds_no_page_data_counts_toward_the_let_go(js, monkeypatch):
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: Places()})
    monkeypatch.setattr(list_text, "carries", lambda system: False)
    async with db.session_factory()() as session:
        posting = await _made(session)
        posting.location = None
        await postings.read_places(session, _fetch(), [posting], T0)
        await postings.read_places(session, _fetch(), [posting], T0 + THREE + timedelta(hours=1))
        assert posting.no_text_reads == 2
        assert not await _owed_at(session, posting, T0 + 2 * THREE + timedelta(hours=3))


async def test_an_own_site_page_that_answers_with_no_posting_counts_and_one_that_is_down_does_not(js):
    from app.jobsearch import ats

    answers = {"status": 200}

    def reply(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(answers["status"], headers={"content-type": "text/html"},
                              text="<html><body><p>Careers</p></body></html>")

    fetch = Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(reply)), per_host_seconds=0)
    async with db.session_factory()() as session:
        posting = await _made(session)
        posting.ats, posting.url = ats.OWN_SITE, "https://careers.example.test/jobs/p1"
        await session.flush()
        await postings.fill_details_told(session, fetch, [posting], T0)
        assert posting.no_text_reads == 1, "a page that answered and holds no posting counts"
        answers["status"] = 503
        await postings.fill_details_told(session, fetch, [posting], T0 + THREE + timedelta(hours=1))
        assert not posting.no_text_reads, "a page that is down clears the count"


async def test_a_failed_reread_of_a_posting_that_holds_text_is_not_let_go_and_sets_no_note(js, page):
    from app.jobsearch.models import Opportunity
    async with db.session_factory()() as session:
        acme = await _acme(session)
        role = Opportunity(owner=OWNER, slug="a-role", company="Acme", title="a role", match_key="acme|a role")
        session.add(role)
        await session.flush()
        posting = _post(acme.id, "p1", opportunity_id=role.id,
                        text="The whole posting, with a good many words in it to be a real text. " * 20)
        session.add(posting)
        await enter_texts(session, posting)
        for n in range(3):
            posting.text_stale_at = T0 + timedelta(days=n)  # the list said it changed
            await _try(session, posting, T0 + timedelta(days=n, hours=1))
        assert not posting.no_text_reads and not posting.no_text_note
        assert role.browser_note is None


async def test_a_text_that_arrives_by_the_browser_clears_the_let_go_and_its_note(js, page):
    from app.jobsearch.models import Opportunity
    from app.jobsearch.postings import hold
    async with db.session_factory()() as session:
        acme = await _acme(session)
        role = Opportunity(owner=OWNER, slug="a-role", company="Acme", title="a role", match_key="acme|a role")
        session.add(role)
        await session.flush()
        posting = _post(acme.id, "p1", opportunity_id=role.id)
        session.add(posting)
        await session.flush()
        await enter_texts(session)
        await _try(session, posting, T0)
        await _try(session, posting, T0 + THREE + timedelta(hours=1))
        assert role.browser_note and posting.no_text_reads == 2
        text = "The whole posting, with a good many words in it to be a real text. " * 20
        await hold.hold(session, posting, hold.plain("browser:page"), put=hold.Put(text, T0), now=T0)
        assert not posting.no_text_reads and not posting.no_text_note
        assert role.browser_note is None
