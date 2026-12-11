"""A job system's list carries its postings' texts again, and a posting is logged with the text its list gave
(docs/PRD.md 28.8a, its list half undone; the owner, 2026-12-08: "yes, A and B"). The later one-posting-at-a-time read
of a text never caught up (it filled nothing on five nights of six), so the list is asked for the texts as it was before
2026-11-27, a text the list gives is kept whatever else about the posting changed, a stale mark is cleared by it, a
validator kept for the text-less list is no answer for the list that carries them, and a posting the list filled is not
also read one by one. The stand-in job system of the tests; every answer is recorded, nothing is asked of the
network."""

from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import func, select

from app import db
from app.jobsearch import actions
from app.jobsearch.employers import core as employers
from app.jobsearch.fetch import polite
from app.jobsearch.fetch.polite import Fetcher
from app.jobsearch.models import JobPosting, RawPosting
from app.jobsearch.postings import index as postings
from app.sites import feed_read, registry
from tests.jobsearch.text_layers import raw_text_of
from tests.support import EXAMPLE_SYSTEM, OWNER

NIGHT = datetime(2026, 11, 5, 5, 0, tzinfo=UTC)
FIRST, SECOND = "2026-11-01T10:00:00-05:00", "2026-11-04T09:30:00-05:00"
BODY = ("The whole posting, " + "with every duty and every need. " * 12).strip()
ETAG = '"v1"'


def _runbook_read():
    for runbook in registry.current().runbooks:
        if runbook.key == EXAMPLE_SYSTEM:
            return runbook, feed_read.of(runbook)
    raise AssertionError("the stand-in job system has no runbook")


def _row(updated: str, *, text: bool) -> dict:
    row = {"id": 11, "title": "Programs Director", "location": {"name": "Springdale"},
           "absolute_url": "https://jobs.acmeco.example.test/openings/11",
           "first_published": "2026-10-20T10:00:00-05:00", "updated_at": updated}
    return {**row, "content": f"<p>{BODY}</p>"} if text else row


class Host:
    """The job system's host as the tests stand it: the list answers `rows`, a 304 to a validator it sent, and the
    posting's own address answers its text; every request is noted."""

    def __init__(self) -> None:
        self.rows: list[dict] = []
        self.asked: list[httpx.Request] = []
        self.etag: str | None = None  # what the list answers its validator with, when it sends one

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        self.asked.append(request)
        if request.url.path.endswith("/jobs/11"):
            return httpx.Response(200, json={**_row(SECOND, text=True), "departments": [{"name": "Programs"}]})
        if "If-None-Match" in request.headers:
            return httpx.Response(304)
        return httpx.Response(200, json={"jobs": self.rows}, headers={"ETag": self.etag} if self.etag else {})

    def fetcher(self) -> Fetcher:
        return Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(self)), per_host_seconds=0)

    def lists(self) -> list[httpx.Request]:
        return [r for r in self.asked if not r.url.path.endswith("/jobs/11")]

    def details(self) -> list[httpx.Request]:
        return [r for r in self.asked if r.url.path.endswith("/jobs/11")]


async def _acme(session):
    acme = await employers.find_or_make(session, OWNER, "Acme")
    acme.ats, acme.board = EXAMPLE_SYSTEM, {"slug": "acme"}
    await session.flush()
    return acme


async def _posting(session) -> JobPosting:
    return (await session.scalars(select(JobPosting).where(JobPosting.ext_id == "11"))).one()


async def _raw_rows(session) -> int:
    return await session.scalar(select(func.count()).select_from(RawPosting)) or 0


async def _read(session, host: Host, acme, day: int) -> dict:
    return await postings.refresh(session, OWNER, host.fetcher(), only=[acme], now=NIGHT + timedelta(days=day))


async def _passed_the_gates(session) -> JobPosting:
    posting = await _posting(session)
    posting.filtered_at, posting.route = NIGHT, "titles"
    await session.flush()
    return posting


async def _owed(session) -> set[str]:
    return {p.ext_id for p in (await session.scalars(select(JobPosting).where(*postings.needing_text(OWNER)))).all()}


def test_the_list_is_asked_for_the_texts_and_its_item_holds_one():
    runbook, read = _runbook_read()
    assert "content" in read.url, "the list asks for the descriptions again"
    assert "text" in read.fields
    made = feed_read.parse_item(read, _row(SECOND, text=True), {"slug": "acme"}, runbook.hosts)
    assert made is not None and made["text"] == BODY
    assert made.updated is not None, "the list still says when a posting changed"


async def test_the_text_the_list_gives_fills_a_posting_held_without_one(js):
    host = Host()
    async with db.session_factory()() as session:
        acme = await _acme(session)
        host.rows = [_row(FIRST, text=False)]
        await _read(session, host, acme, 0)
        await _passed_the_gates(session)
        assert await raw_text_of(session, await _posting(session)) == ""
        host.rows = [_row(FIRST, text=True)]  # nothing else about the posting changed
        await _read(session, host, acme, 1)
        assert BODY in await raw_text_of(session, await _posting(session))
        assert await _owed(session) == set(), "a posting the list filled is owed nothing"


async def test_a_list_that_says_nothing_new_of_a_posting_with_its_text_writes_nothing(js):
    host = Host()
    async with db.session_factory()() as session:
        acme = await _acme(session)
        host.rows = [_row(FIRST, text=True)]
        await _read(session, host, acme, 0)
        held = await _raw_rows(session)
        assert held >= 1
        await _read(session, host, acme, 1)
        assert await _raw_rows(session) == held, "the same item is no new row"


async def test_a_stale_marked_posting_is_refilled_from_the_list_and_unmarked(js):
    host = Host()
    async with db.session_factory()() as session:
        acme = await _acme(session)
        host.rows = [_row(FIRST, text=False)]
        await _read(session, host, acme, 0)
        host.rows = [_row(SECOND, text=False)]
        await _read(session, host, acme, 1)
        assert (await _posting(session)).text_stale_at is not None, "the control: a change marks the text stale"
        host.rows = [_row(SECOND, text=True)]
        await _read(session, host, acme, 2)
        posting = await _posting(session)
        assert posting.text_stale_at is None and BODY in await raw_text_of(session, posting)


async def test_a_list_that_changed_and_carries_the_text_marks_nothing_stale(js):
    host = Host()
    async with db.session_factory()() as session:
        acme = await _acme(session)
        host.rows = [_row(FIRST, text=True)]
        await _read(session, host, acme, 0)
        host.rows = [_row(SECOND, text=True)]
        await _read(session, host, acme, 1)
        assert (await _posting(session)).text_stale_at is None, "the list gave the changed text itself"


async def test_a_validator_kept_for_the_list_without_texts_is_no_answer_for_the_list_that_carries_them(js):
    runbook, read = _runbook_read()
    host = Host()
    old_list = read.url.split("?")[0]  # the address the list was read at before it carried the texts
    old_address = feed_read._address(old_list, feed_read.parts_of(read, {"slug": "acme"}, runbook.hosts), None)
    async with db.session_factory()() as session:
        acme = await _acme(session)
        acme.read_validator = {"url": old_address, "etag": ETAG, "modified": None,
                               "at": (NIGHT - timedelta(days=1)).isoformat()}
        await session.flush()
        host.rows, host.etag = [_row(FIRST, text=True)], '"v2"'
        got = await _read(session, host, acme, 0)
        (asked,) = host.lists()
        assert "If-None-Match" not in asked.headers, "the first read after the change downloads the board whole"
        assert got["unchanged"] == 0 and got["new"] == 1
        assert BODY in await raw_text_of(session, await _posting(session))
        assert acme.read_validator is not None and acme.read_validator["url"] != old_address
        assert acme.read_validator["etag"] == '"v2"'


async def test_a_posting_the_list_filled_is_not_read_again_one_by_one(js, monkeypatch):
    host = Host()
    monkeypatch.setattr(polite, "make", host.fetcher)
    async with db.session_factory()() as session:
        acme = await _acme(session)
        host.rows = [_row(FIRST, text=True)]
        await _read(session, host, acme, 0)
        await _passed_the_gates(session)
        done = await actions.read_descriptions(session, None, {"owner": OWNER, "details_per_night": -1})
        assert done["filled"] == 0 and host.details() == [], "no request for the one posting: the list gave its text"
