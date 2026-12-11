"""A job system's list is asked whether it changed before it is downloaded again: the validator the host sent with the
last full read (ETag, Last-Modified) goes back with the next nights' reads, a 304 is "nothing new" (nothing parsed,
stored or closed, no empty board, a successful read), a host that sends none is read as before, and the periodic full
read never sends one (docs/PRD.md 28.8b; the owner, 2026-11-27: "yes to all4"). Answers are recorded; no network."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
from sqlalchemy import select

from app import db
from app.jobsearch import adapters
from app.jobsearch.adapters import Listing, _posting
from app.jobsearch.employers import core as employers
from app.jobsearch.fetch import host_stops
from app.jobsearch.fetch.polite import Fetcher
from app.jobsearch.models import BrowserDomain, Employer, JobPosting
from app.jobsearch.postings import index as postings
from app.settings import settings
from app.sites import feed_read, registry
from tests.support import EXAMPLE_SYSTEM, OWNER

NIGHT = datetime(2026, 11, 5, 5, 0, tzinfo=UTC)
ETAG, MODIFIED = '"v1"', "Wed, 04 Nov 2026 10:00:00 GMT"


def _feed():
    for runbook in registry.current().runbooks:
        read = feed_read.of(runbook) if runbook.kind == "job_system" else None
        if read is not None and read.paging is None and read.post is None and read.kind == "request":
            return runbook, read
    raise AssertionError("no shipped job system reads its list with one plain GET")


def _row(n: int) -> dict:
    return {"id": n, "title": f"Programs Director {n}", "location": {"name": "Springdale"},
            "absolute_url": f"https://jobs.acmeco.example.test/openings/{n}",
            "first_published": "2026-10-20T10:00:00-05:00", "updated_at": "2026-11-01T10:00:00-05:00"}


def _fetch(answer):
    asked: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        asked.append(request)
        return answer(request)

    fetch = Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(handle)), per_host_seconds=0)
    return fetch, asked


def _list_of(read, rows, **headers) -> httpx.Response:
    body: object = rows
    for key in reversed(read.items.split(".")):
        if key:
            body = {key: body}
    return httpx.Response(200, json=body, headers=headers)


async def _read(fetch, runbook, read, held):
    token = feed_read.VALIDATOR.set(held)
    try:
        return await feed_read.read_board(fetch, read, {"slug": "acmeco"}, who="Feed", hosts=runbook.hosts)
    finally:
        feed_read.VALIDATOR.reset(token)


def _held(read) -> dict:
    return {"url": feed_read._address(read.url, feed_read.parts_of(read, {"slug": "acmeco"}, ()), None),
            "etag": ETAG, "modified": MODIFIED}


async def test_the_list_that_answers_200_gives_the_validator_its_host_sent_and_none_when_it_sends_none():
    runbook, read = _feed()
    rows = [_row(1)]
    fetch, _ = _fetch(lambda r: _list_of(read, rows, ETag=ETAG, **{"Last-Modified": MODIFIED}))
    got = await _read(fetch, runbook, read, None)
    assert got.validator is not None and got.validator["etag"] == ETAG and got.validator["modified"] == MODIFIED
    assert got.validator["url"].startswith("https://") and not got.unchanged
    bare, _ = _fetch(lambda r: _list_of(read, rows))
    assert (await _read(bare, runbook, read, None)).validator is None


async def test_the_next_read_sends_the_validator_and_a_304_is_nothing_new_with_nothing_parsed():
    runbook, read = _feed()
    fetch, asked = _fetch(lambda r: httpx.Response(304))
    got = await _read(fetch, runbook, read, _held(read))
    assert got.unchanged and got.postings == [] and got.validator is None
    assert asked[0].headers["If-None-Match"] == ETAG and asked[0].headers["If-Modified-Since"] == MODIFIED


async def test_nothing_is_sent_when_no_validator_is_held_or_it_was_kept_for_another_address():
    runbook, read = _feed()
    fetch, asked = _fetch(lambda r: _list_of(read, [_row(1)]))
    await _read(fetch, runbook, read, None)
    await _read(fetch, runbook, read, {**_held(read), "url": "https://jobs.acmeco.example.test/other"})
    assert asked and all("If-None-Match" not in r.headers and "If-Modified-Since" not in r.headers for r in asked)
    await _read(fetch, runbook, read, _held(read))  # the control: the address it was kept for does send them
    assert asked[-1].headers["If-None-Match"] == ETAG and asked[-1].headers["If-Modified-Since"] == MODIFIED


async def test_a_304_is_a_successful_read_that_forgets_a_first_refusal(js):
    runbook, read = _feed()
    host = "acmeco.example.test"
    async with db.session_factory()() as session:
        await host_stops.load(session, settings.owner)
    try:
        await host_stops.record_fetch_refusal(host, 403)
        async with db.session_factory()() as session:
            row = await session.scalar(select(BrowserDomain).where(BrowserDomain.owner == settings.owner))
            assert row is not None and row.refusals == 1
            row.stopped_until = NIGHT - timedelta(days=30)  # the pause is over
            await session.commit()
        fetch, _ = _fetch(lambda r: httpx.Response(304))
        got = await _read(fetch, runbook, read, _held(read))
        assert got.unchanged
        await host_stops.record_fetch_success(host, 304)  # the real function, as the polite fetcher calls it
        async with db.session_factory()() as session:
            row = await session.scalar(select(BrowserDomain).where(BrowserDomain.owner == settings.owner))
            assert row.refusals == 0 and row.stopped_at is None
    finally:
        host_stops.reset()


def test_the_periodic_full_read_never_sends_a_validator_and_a_bad_one_is_never_sent():
    held = {"url": "https://x.example.test/list", "etag": ETAG, "modified": None, "at": NIGHT.isoformat()}
    one = SimpleNamespace(read_validator=held)
    assert postings.validator_to_send(one, NIGHT + timedelta(days=6), 6.5) == held
    assert postings.validator_to_send(one, NIGHT + timedelta(days=6.5), 6.5) is None, "the full read is due"
    assert postings.validator_to_send(one, NIGHT - timedelta(hours=1), 6.5) is None, "a clock that went back"
    for bad in (None, {}, {"url": "u", "at": NIGHT.isoformat()}, {**held, "at": "never"}):
        assert postings.validator_to_send(SimpleNamespace(read_validator=bad), NIGHT, 6.5) is None


class _Board:
    """Answers for the refresh as the feed adapter would: it looks at `feed_read.VALIDATOR` and says what it saw."""

    def __init__(self):
        self.answers: list = []
        self.saw: list = []

    async def read(self, fetch, board):
        self.saw.append(feed_read.VALIDATOR.get())
        return self.answers.pop(0)

    async def detail(self, fetch, board, posting):
        return {}


def _posted(n: int):
    return _posting(raw={"id": n}, ext_id=str(n), title=f"Programs Role {n}", location="Remote", work_mode="remote",
                    url=f"https://boards.example.test/acme/jobs/{n}", text="x" * 400, posted="2026-11-01")


async def _acme(session) -> Employer:
    acme = await employers.find_or_make(session, OWNER, "Acme")
    acme.ats, acme.board = EXAMPLE_SYSTEM, {"slug": "acme"}
    await session.flush()
    return acme


async def test_a_refresh_keeps_the_validator_then_a_304_changes_nothing_and_a_full_read_is_made_when_it_is_due(
        js, monkeypatch):
    board = _Board()
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: board})
    fetch, _ = _fetch(lambda r: httpx.Response(404))
    kept = {"url": "https://x.example.test/list", "etag": ETAG, "modified": None}
    async with db.session_factory()() as session:
        acme = await _acme(session)
        board.answers = [Listing([_posted(1), _posted(2)], validator=kept)]
        first = await postings.refresh(session, OWNER, fetch, only=[acme], now=NIGHT)
        assert first["new"] == 2 and first["unchanged"] == 0 and board.saw == [None]
        assert acme.read_validator == {**kept, "at": NIGHT.isoformat()}

        night2 = NIGHT + timedelta(days=1)
        board.answers = [Listing([], unchanged=True)]
        second = await postings.refresh(session, OWNER, fetch, only=[acme], now=night2)
        assert board.saw[1] == acme.read_validator and second["unchanged"] == 1
        assert (second["new"], second["closed"], second["failed"], second["faults"]) == (0, 0, 0, [])
        assert acme.fetch_ok is True and acme.fetch_kind is None and acme.fetched_at == night2
        assert acme.open_roles == 2 and acme.read_validator["at"] == NIGHT.isoformat(), "the full read's time stands"
        rows = (await session.scalars(select(JobPosting).where(JobPosting.employer_id == acme.id))).all()
        assert len(rows) == 2 and all(r.closed_at is None for r in rows)

        night8 = NIGHT + timedelta(days=7)  # a full read is due: no validator goes, and the host's new one is kept
        board.answers = [Listing([_posted(1), _posted(2)], validator={**kept, "etag": '"v2"'})]
        await postings.refresh(session, OWNER, fetch, only=[acme], now=night8)
        assert board.saw[2] is None and acme.read_validator["etag"] == '"v2"'
        assert acme.read_validator["at"] == night8.isoformat()

        board.answers = [Listing([_posted(1)])]  # a host that sends none any more: none is kept
        await postings.refresh(session, OWNER, fetch, only=[acme], now=night8 + timedelta(days=1))
        assert acme.read_validator is None
