"""The night's board read saves each board as it is read (the owner, 2026-11-29: "Save each board as it's read rather
than at the end, so a crash or the night's end loses nothing"; PRD 28.17). Old: a board's sites and counts were noted
when the next board's result was handed over, so a read killed while the third board was being read had its second
board's postings saved but not its counts or its site noted, and the night's request counts, kept for tomorrow's plan,
were written only when the whole part ended. New: each board is noted as it ends. A fake read of three boards, the
third never answering, is killed at the night's end (a cancel): the first two boards' postings, counts, sites and
request counts are kept. Fakes only; no network."""

import asyncio
import time
from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import actions, adapters
from app.jobsearch.adapters import Listing, _posting
from app.jobsearch.employers import core as employers
from app.jobsearch.fetch import groups
from app.jobsearch.fetch.polite import Fetcher
from app.jobsearch.models import JobPosting, ReadGroup
from app.jobsearch.postings import index as postings
from app.jobsearch.postings import read_progress, site_reads
from app.sites import skills, where
from tests.jobsearch.test_board_read_survives_busy import _a_running_read, _started
from tests.night._clock import virtual
from tests.support import EXAMPLE_SYSTEM, OWNER

NIGHT = datetime(2026, 11, 29, 5, 0, tzinfo=UTC)
PER_BOARD = 3  # the postings each answering board lists


def _listing(slug: str) -> Listing:
    rows = [_posting(raw={"id": n}, ext_id=f"{slug}-{n}", title=f"Programs Role {n}", location="Remote",
                     work_mode="remote", url=f"https://boards.example.test/{slug}/{n}",
                     text=f"<p>Lead the programs team, number {n}, and report to the board.</p>", posted="2026-11-28")
            for n in range(PER_BOARD)]
    return Listing(rows)


class ThirdNeverAnswers:
    """The first two boards asked answer; the third waits for ever (the read is killed at the night's end). The boards
    of one job system are read one at a time, in the night's drawn order, so which board is third is not fixed."""

    def __init__(self):
        self.asked: list[str] = []

    async def read(self, fetch, board):
        self.asked.append(board["slug"])
        if len(self.asked) == 3:
            await asyncio.Event().wait()
        return _listing(board["slug"])

    async def detail(self, fetch, board, posting):
        return {}


def _fetch() -> Fetcher:
    return Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(404))), per_host_seconds=0)


async def _kept_postings() -> list[str]:
    async with db.session_factory()() as session:
        return sorted(await session.scalars(select(JobPosting.ext_id).where(JobPosting.owner == OWNER)))


@virtual
async def test_a_built_in_read_killed_in_its_third_board_keeps_the_first_two_boards_and_their_counts(js, monkeypatch):
    fake = ThirdNeverAnswers()
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: fake})
    monkeypatch.setattr(postings.ats, "board_url", lambda system, board: f"https://jobs.example.test/{board['slug']}")
    run_id = await _a_running_read()
    read_progress.READ_RUN.set(run_id)
    async with db.session_factory()() as session:
        boards = []
        for n in range(3):
            e = await employers.find_or_make(session, OWNER, f"Board {n}")
            e.ats, e.board = EXAMPLE_SYSTEM, {"slug": f"b{n}"}
            boards.append(e)
        await session.commit()
        ids = {str(e.id): e.board["slug"] for e in boards}

    async def read(into):
        async with db.session_factory()() as part:
            return await postings.refresh(part, OWNER, _fetch(), now=NIGHT, into=into)

    async with db.session_factory()() as session:
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(1.5):
                await actions._part(session, "the employers' boards", read)
    first_two = fake.asked[:2]
    assert len(fake.asked) == 3
    assert await _kept_postings() == sorted(f"{slug}-{n}" for slug in first_two for n in range(PER_BOARD))
    noted = await read_progress.counts_noted()
    assert (noted["employers"], noted["seen"], noted["new"]) == (3, 2 * PER_BOARD, 2 * PER_BOARD)
    done = (await _started(run_id))["sites_done"]
    assert sorted(ids[i] for i in done) == sorted(first_two), "the two that ended are noted as read"


async def test_each_boards_request_count_is_kept_as_it_ends_for_tomorrows_plan(js):
    """Old: `Night.save` ran once, when the part ended. New: `save_requests` keeps the running totals at each board."""
    night = groups.Night("n", window_seconds=100)
    night.add("1", "sys:example", "sys:example")
    async with db.session_factory()() as session:
        night.pacer("sys:example").done = 7
        await night.save_requests(session, OWNER)
        await session.commit()
        night.pacer("sys:example").done = 12
        await night.save_requests(session, OWNER)
        await session.commit()
    async with db.session_factory()() as session:
        rows = (await session.scalars(select(ReadGroup).where(ReadGroup.owner == OWNER))).all()
    assert [(r.group_key, r.last_requests) for r in rows] == [("sys:example", 12)], "the latest total, one row"


HOSTS = ("one.example.test", "two.example.test", "three.example.test")
RECIPE = {"kind": "request", "method": "GET", "url": "https://{host}/api/jobs", "items": "data",
          "fields": {"title": "name", "url": "path", "ext_id": "id", "location": "loc"},
          "url_prefix": "https://{host}"}


@virtual
async def test_a_sites_read_killed_in_its_third_site_keeps_the_first_two_sites_and_their_counts(js):
    """The sites read by a skill are saved the same way: each site as it ends."""
    asked: list[str] = []

    async def answer(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if request.url.path != "/api/jobs":
            return httpx.Response(404)
        asked.append(host)
        if len(asked) == 3:  # the third site asked waits for ever
            await asyncio.Event().wait()
        rows = [{"id": f"{host}-{n}", "name": f"Programs Role {n}", "path": f"/jobs/{n}", "loc": "Remote"}
                for n in range(PER_BOARD)]
        return httpx.Response(200, json={"data": rows})

    run_id = await _a_running_read()
    read_progress.READ_RUN.set(run_id)
    async with db.session_factory()() as session:
        for host in HOSTS:
            site = await where.add(session, OWNER, f"https://{host}/remote", "job_board")
            recipe = {k: (v.replace("{host}", host) if isinstance(v, str) else v) for k, v in RECIPE.items()}
            await skills.save_skill(session, OWNER, site.id, recipe)
        await session.commit()
    fetch = Fetcher(httpx.AsyncClient(transport=httpx.MockTransport(answer)), per_host_seconds=0)

    async def read(into):
        async with db.session_factory()() as part:
            _built_in, reads = await site_reads.plan(part, OWNER, [])
            return await site_reads.refresh(part, OWNER, fetch, reads, NIGHT, into=into)

    async with db.session_factory()() as session:
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(1.5):
                await actions._part(session, "the sites' skills", read)
    assert await _kept_postings() == sorted(f"{h}-{n}" for h in asked[:2] for n in range(PER_BOARD))
    noted = await read_progress.counts_noted()
    assert (noted["employers"], noted["seen"], noted["new"]) == (3, 2 * PER_BOARD, 2 * PER_BOARD)
    assert len((await _started(run_id))["sites_done"]) == 2


class CutByTheBlocksEnd:
    """A board whose read is cut short by the end of the block of ticked hours: it lists some postings and the read's
    time is out before its last page."""

    async def read(self, fetch, board):
        listing = _listing(board["slug"])
        listing.truncated = True
        fetch.deadline = time.monotonic() - 1.0  # the block's end has come
        return listing

    async def detail(self, fetch, board, posting):
        return {}


async def test_a_board_the_blocks_end_cut_is_stored_with_what_was_read_and_not_noted_as_read(js, monkeypatch):
    """New (the owner, 2026-11-28; PRD 25.10): a read cut at a block's end goes on in the day's next block, so the board
    it cut is kept with the postings it listed but is not among the sites noted as read, which the next block skips.
    Old: it was noted as read, and its unread rows waited for tomorrow."""
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: CutByTheBlocksEnd()})
    monkeypatch.setattr(postings.ats, "board_url", lambda system, board: f"https://jobs.example.test/{board['slug']}")
    run_id = await _a_running_read()
    read_progress.READ_RUN.set(run_id)
    async with db.session_factory()() as session:
        e = await employers.find_or_make(session, OWNER, "Board cut")
        e.ats, e.board = EXAMPLE_SYSTEM, {"slug": "cut"}
        await session.commit()

    async def read(into):
        async with db.session_factory()() as part:
            return await postings.refresh(part, OWNER, _fetch(), now=NIGHT, into=into)

    async with db.session_factory()() as session:
        await actions._part(session, "the employers' boards", read)
    assert await _kept_postings() == sorted(f"cut-{n}" for n in range(PER_BOARD)), "what it listed is kept"
    assert "sites_done" not in await _started(run_id) or not (await _started(run_id))["sites_done"]


async def test_a_built_in_board_whose_save_fails_busy_is_not_noted_as_read_and_is_read_again(js, monkeypatch):
    """night-read-02: the board was noted as done before its save, so a busy save lost it for the day."""
    from app.errors import Busy

    class Fine:
        async def read(self, fetch, board):
            return _listing(board["slug"])

        async def detail(self, fetch, board, posting):
            return {}

    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: Fine()})
    monkeypatch.setattr(postings.ats, "board_url", lambda system, board: f"https://jobs.example.test/{board['slug']}")
    run_id = await _a_running_read()
    read_progress.READ_RUN.set(run_id)
    async with db.session_factory()() as session:
        e = await employers.find_or_make(session, OWNER, "Busy Board")
        e.ats, e.board = EXAMPLE_SYSTEM, {"slug": "busy"}
        await session.commit()
    real = postings.store
    fail = {"on": True}

    async def store(*a, **k):
        if fail["on"]:
            raise Busy()
        return await real(*a, **k)

    monkeypatch.setattr(postings, "store", store)

    async def read():
        async with db.session_factory()() as part:
            counts = {}
            await postings.refresh(part, OWNER, _fetch(), now=NIGHT, into=counts)
            await part.commit()
            return counts["counts"]

    first = await read()
    assert (first["unread"], first["failed"]) == (1, 0)
    assert (await _started(run_id)).get("sites_done") in (None, []), "a board that was not saved is not noted as read"
    fail["on"] = False
    again = await read()
    assert again["new"] == PER_BOARD and again["unread"] == 0
