"""A list that carries no text (a job system whose list gives none, or an item that leaves it out): a text is fetched
only for a posting that passes the gates, or whose list says it changed since the text was read (docs/PRD.md 28.8a; the
owner, 2026-11-27: "yes to all4"). The shipped job system's own list carries its texts again (2.58.5, the owner,
2026-12-08: "yes, A and B"; test_list_carries_texts.py); these cases read items the list gave without one. Every answer
is recorded, nothing is asked of the network."""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import httpx
import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import adapters
from app.jobsearch.adapters import Listing
from app.jobsearch.employers import core as employers
from app.jobsearch.fetch import polite
from app.jobsearch.fetch.polite import Fetcher
from app.jobsearch.models import JobPosting
from app.jobsearch.postings import index as postings
from app.jobsearch.postings import list_text
from app.sites import feed_read, registry
from tests.jobsearch.text_layers import raw_text_of
from tests.support import EXAMPLE_SYSTEM, OWNER

NIGHT = datetime(2026, 11, 5, 5, 0, tzinfo=UTC)
LISTED = "2026-11-01T10:00:00-05:00"
EDITED = "2026-11-04T09:30:00-05:00"


def _runbook_feed():
    """The shipped job system whose list names when a posting changed and whose text comes from the detail call."""
    for runbook in registry.current().runbooks:
        read = feed_read.of(runbook) if runbook.kind == "job_system" else None
        if read is not None and read.updated and read.detail is not None and "text" in read.detail.fields:
            return runbook, read
    raise AssertionError("no shipped job system reads its texts from a detail call")


def _row(n: int, updated: str = LISTED) -> dict:
    return {"id": n, "title": f"Programs Director {n}", "location": {"name": "Springdale"},
            "absolute_url": f"https://jobs.acmeco.example.test/openings/{n}",
            "first_published": "2026-10-20T10:00:00-05:00", "updated_at": updated}


def test_the_postings_own_answer_gives_the_text_and_the_department_the_list_no_longer_carries():
    runbook, read = _runbook_feed()
    assert read.detail is not None and read.detail.url is not None
    assert {"text", "department", "posted", "location"} <= set(read.detail.fields)
    assert urlsplit(read.detail.url).hostname == urlsplit(read.url).hostname and "{ext_id}" in read.detail.url


async def test_the_detail_is_one_request_for_the_one_posting_and_reads_its_text_and_department():
    runbook, read = _runbook_feed()
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        asked.append(str(request.url))
        return httpx.Response(200, json={"id": 7, "content": "<p>Lead the programs team.</p>",
                                         "departments": [{"name": "Programs"}], "updated_at": EDITED})

    fetch = Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(answer)), per_host_seconds=0)
    got = await feed_read.read_detail(fetch, read, {"slug": "acmeco"}, {"ext_id": "7"}, who="Feed",
                                      hosts=runbook.hosts)
    assert asked == [read.detail.url.format(slug="acmeco", ext_id="7")]
    assert got["text"] == "Lead the programs team." and got["department"] == "Programs"


# --- the store: a list that says a posting changed ----------------------------------------------------------------


def _listed(n: int, updated: datetime | None):
    runbook, read = _runbook_feed()
    row = _row(n, updated.isoformat() if updated else LISTED)
    made = feed_read.parse_item(read, row, {"slug": "acmeco"}, runbook.hosts)
    assert made is not None
    if updated is None:
        made.updated = None
    return made


async def _acme(session):
    acme = await employers.find_or_make(session, OWNER, "Acme")
    acme.ats, acme.board = EXAMPLE_SYSTEM, {"slug": "acmeco"}
    await session.flush()
    return acme


async def _store(session, acme, listing, now, *, sliced: bool):
    counts = dict.fromkeys(("seen", "new", "closed", "reopened"), 0)
    await postings.store(session, OWNER, listing, source_id=acme.id, ats_name=EXAMPLE_SYSTEM, company=acme.name,
                         now=now, counts=counts, sliced=sliced)
    return counts


async def _posting(session, ext_id: str) -> JobPosting:
    return (await session.scalars(select(JobPosting).where(JobPosting.ext_id == ext_id))).one()


@pytest.mark.parametrize("sliced", [True, False])
async def test_a_posting_the_list_says_changed_after_the_last_list_has_its_text_marked_stale(js, sliced):
    first, then = datetime(2026, 11, 1, 15, tzinfo=UTC), datetime(2026, 11, 4, 14, 30, tzinfo=UTC)
    async with db.session_factory()() as session:
        acme = await _acme(session)
        await _store(session, acme, Listing([_listed(1, first), _listed(2, first)]), NIGHT - timedelta(days=3),
                     sliced=sliced)
        one = await _posting(session, "1")
        assert one.listed_updated_at == first and one.text_stale_at is None, "a new posting is read as a thin one"
        await _store(session, acme, Listing([_listed(1, then), _listed(2, first)]), NIGHT, sliced=sliced)
        one, two = await _posting(session, "1"), await _posting(session, "2")
        assert one.listed_updated_at == then and one.text_stale_at == then
        assert two.listed_updated_at == first and two.text_stale_at is None


@pytest.mark.parametrize("sliced", [True, False])
async def test_a_list_that_says_nothing_of_a_change_marks_nothing(js, sliced):
    async with db.session_factory()() as session:
        acme = await _acme(session)
        await _store(session, acme, Listing([_listed(1, None)]), NIGHT - timedelta(days=1), sliced=sliced)
        await _store(session, acme, Listing([_listed(1, None)]), NIGHT, sliced=sliced)
        one = await _posting(session, "1")
        assert one.listed_updated_at is None and one.text_stale_at is None


# --- what is fetched ----------------------------------------------------------------------------------------------


@dataclass
class Board:
    """A job system's reader: it lists what it is told and gives a page for each posting, noting which it was asked."""

    asked: list[str] = field(default_factory=list)

    async def read(self, fetch, board):
        return Listing([])

    async def detail(self, fetch, board, posting):
        self.asked.append(posting["ext_id"])
        return {"text": f"The whole posting {posting['ext_id']}, " + "with every duty and every need. " * 12}


@pytest.fixture
def board(monkeypatch):
    reader = Board()
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: reader})
    # This file is about a list that carries no texts (one that does waits for its board: `list_text`, PRD 28.8a).
    monkeypatch.setattr(list_text, "carries", lambda system: False)
    monkeypatch.setattr(polite, "make", lambda: Fetcher(
        httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(404))), per_host_seconds=0))
    return reader


async def _the_set(session) -> set[str]:
    return {p.ext_id for p in (await session.scalars(select(JobPosting).where(*postings.needing_text(OWNER)))).all()}


async def test_a_posting_with_its_text_is_read_again_only_when_the_list_said_it_changed_and_once(js, board):
    from app.jobsearch import actions

    before, edited = datetime(2026, 11, 1, 15, tzinfo=UTC), datetime(2026, 11, 4, 14, 30, tzinfo=UTC)
    async with db.session_factory()() as session:
        acme = await _acme(session)
        for n in (1, 2):
            session.add(JobPosting(
                owner=OWNER, employer_id=acme.id, ats=EXAMPLE_SYSTEM, ext_id=str(n), company="Acme",
                title=f"Programs Director {n}", first_seen=before, last_seen=before, links=[],
                filtered_at=before, route="titles", detail_at=NIGHT - timedelta(hours=2), listed_updated_at=before))
        await session.flush()
        await db.release_if_free(session)
        await _store(session, acme, Listing([_listed(1, edited), _listed(2, before)]), NIGHT, sliced=True)
        assert await _the_set(session) == {"1", "2"}, "both are thin: neither holds a text yet"
        first = await actions.read_descriptions(session, None, {"owner": OWNER, "details_per_night": -1})
        assert first["filled"] == 2 and sorted(board.asked) == ["1", "2"]
        assert await _the_set(session) == set(), "a text read is not read again, and its stale mark is cleared"
        board.asked.clear()
        assert (await _posting(session, "1")).text_stale_at is None
        assert await raw_text_of(session, await _posting(session, "1"))
        await _store(session, acme, Listing([_listed(1, edited), _listed(2, before)]), NIGHT + timedelta(days=1),
                     sliced=True)
        assert await _the_set(session) == set(), "the same list the next night says nothing changed"
        later = edited + timedelta(days=1)
        await _store(session, acme, Listing([_listed(1, later), _listed(2, before)]), NIGHT + timedelta(days=2),
                     sliced=True)
        assert await _the_set(session) == {"1"}, "a text that has one is read again once the list says it changed"
        await actions.read_descriptions(session, None, {"owner": OWNER, "details_per_night": -1})
        assert board.asked == ["1"]
        assert await _the_set(session) == set()


async def test_a_stale_text_is_read_again_though_the_posting_was_tried_lately(js, board):
    """A text tried within `DETAIL_RETRY_DAYS` waits that long when it is thin; a change the list reports does not."""
    when = datetime.now(UTC)
    async with db.session_factory()() as session:
        acme = await _acme(session)
        session.add(JobPosting(owner=OWNER, employer_id=acme.id, ats=EXAMPLE_SYSTEM, ext_id="1", company="Acme",
                               title="Programs Director 1", first_seen=when, last_seen=when, links=[],
                               filtered_at=when, route="titles", detail_at=when - timedelta(hours=1),
                               listed_updated_at=when, text_stale_at=when))
        await session.flush()
        assert await _the_set(session) == {"1"}
        (await _posting(session, "1")).text_stale_at = None
        await session.flush()
        assert await _the_set(session) == set(), "thin but tried an hour ago: it waits"
