"""Owed posting texts go before a job system's next new board read (the owner, 2026-12-08: "yes, A and B"; the
Kanban rule of 2026-12-03, docs/PRD.md 28.5k: "leads we already have go before new reads"). The texts of a job
system's owed postings (`needing_text`) are read beside the night's boards by the same one mechanism the browser
queue's items use (`groups.set_ready`, the group's lease, `YIELD_SECONDS`): a board's turn of the group does not
start while one of its owed texts could run now, a board in flight is never cut, a group whose board is stopped or
resting does not hold its boards, a job system read only in the page browser is never read plainly, and with no text
able to run the boards go on. The step after the boards stays for what is left. Stand-ins for the reader; no
network. Everything is made up."""

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from app import db
from app.jobsearch import actions, adapters
from app.jobsearch.employers import core as employers
from app.jobsearch.fetch import groups, polite
from app.jobsearch.fetch.polite import Fetcher
from app.jobsearch.measures.pay_place import match_key
from app.jobsearch.models import JobPosting
from app.jobsearch.postings import index as postings
from app.jobsearch.postings import list_text, texts_first
from tests.jobsearch.text_layers import enter_texts, holding
from tests.support import EXAMPLE_SYSTEM, OWNER, load_profile

SEEN = datetime.now(UTC) - timedelta(days=2)
GROUP = groups.SYSTEM_PREFIX + EXAMPLE_SYSTEM


@dataclass
class Reader:
    """A job system's reader: a page for each posting, noting in `order` that it was asked (and the board's turns that
    began, which the tests add to the same list)."""

    order: list[str] = field(default_factory=list)
    page_only: bool = False

    async def detail(self, fetch, board, posting):
        self.order.append(f"text:{posting['ext_id']}")
        return {"text": f"The whole posting for {posting['title']}. " * 20}


@pytest.fixture
def reader(monkeypatch):
    found = Reader()
    monkeypatch.setattr(adapters, "ADAPTERS", {EXAMPLE_SYSTEM: found})
    # The stand-in is a system whose list carries no texts: its owed texts are read one by one (a system whose list
    # carries them waits for its board, `test_list_filled_not_one_by_one.py`).
    monkeypatch.setattr(list_text, "carries", lambda system: False)
    monkeypatch.setattr(polite, "make", lambda: Fetcher(
        httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(404))), per_host_seconds=0))
    groups._READY.clear()
    yield found
    groups._READY.clear()


async def _owed(count: int, employers_of: tuple[str, ...] = ("Acme",)) -> None:
    """`count` owed postings for each of the employers on the job system."""
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        for name in employers_of:
            made = await employers.find_or_make(session, OWNER, name)
            made.ats, made.board = EXAMPLE_SYSTEM, {"slug": name.lower()}
            await session.flush()
            session.add_all([holding(JobPosting(
                owner=OWNER, employer_id=made.id, ext_id=f"{name}-p{n}", company=name, title=f"{name}-p{n}",
                ats=EXAMPLE_SYSTEM, match_key=match_key(name, f"p{n}"), first_seen=SEEN, last_seen=SEEN, links=[],
                filtered_at=SEEN, route="titles", url=f"https://jobs.example.test/{name}/p{n}"), None)
                for n in range(count)])
        await enter_texts(session)
        await session.commit()


async def _still_owed() -> int:
    async with db.session_factory()() as session:
        return len((await session.scalars(select(JobPosting.id).where(*postings.needing_text(OWNER)))).all())


async def _until(done, seconds: float = 5.0) -> None:
    """Let the loop run until `done()` (real time: the tests' stand-ins take no pace)."""
    end = asyncio.get_running_loop().time() + seconds
    while not done():
        assert asyncio.get_running_loop().time() < end, "the read did not get there"
        await asyncio.sleep(0.01)


async def _board_turn(order: list[str], keep: asyncio.Event | None = None) -> None:
    """A new board's turn of the group, as the night's read takes it."""
    async with groups.site_turn(GROUP, "a-board", groups.TURN):
        order.append("board:begun")
        if keep is not None:
            await keep.wait()
        order.append("board:done")


async def test_a_groups_owed_texts_are_read_before_its_next_board_turn(js, reader):
    await _owed(5)
    async with texts_first.alongside(OWNER, -1, polite.make()):
        turn = asyncio.create_task(_board_turn(reader.order))
        await _until(lambda: "board:begun" in reader.order)
        await turn
    texts = [e for e in reader.order if e.startswith("text:")]
    assert len(texts) == 5, "every owed text was read"
    assert reader.order.index("board:begun") == 5, "and all of them before the board's turn began"
    assert await _still_owed() == 0


async def test_no_board_turn_is_handed_the_lease_between_the_sites_of_a_slice(js, reader):
    """A slice holds the group's lease for all its sites (two employers' postings here): the lease is not free between
    the first site's texts and the second's, so a board's turn waiting for it is never handed it in the gap."""
    await _owed(3, ("Acme", "Bravo"))
    async with texts_first.alongside(OWNER, -1, polite.make()):
        turn = asyncio.create_task(_board_turn(reader.order))
        await _until(lambda: "board:begun" in reader.order)
        await turn
    assert reader.order.index("board:begun") == 6, "all six texts, both employers', and then the board"


async def test_a_board_in_flight_is_never_cut_for_a_text(js, reader):
    await _owed(3)
    release = asyncio.Event()
    turn = asyncio.create_task(_board_turn(reader.order, release))
    await _until(lambda: "board:begun" in reader.order)
    async with texts_first.alongside(OWNER, -1, polite.make()):
        await asyncio.sleep(0.2)
        assert reader.order == ["board:begun"], "no text takes the lease from the board that holds it"
        release.set()
        await turn
        await _until(lambda: len(reader.order) == 5)
        while await _still_owed():  # the slice that read them is saved as it ends
            await asyncio.sleep(0.01)
    assert reader.order[:2] == ["board:begun", "board:done"]


async def test_a_group_whose_board_is_stopped_does_not_hold_its_boards(js, reader, monkeypatch):
    await _owed(3)
    monkeypatch.setattr(postings.host_stops, "stopped_reason", lambda link, now=None: "refused")
    async with texts_first.alongside(OWNER, -1, polite.make()):
        turn = asyncio.create_task(_board_turn(reader.order))
        await _until(lambda: "board:begun" in reader.order)
        await turn
    assert reader.order == ["board:begun", "board:done"], "no text of a stopped board was asked, and the board went on"
    assert await _still_owed() == 3


async def test_a_job_system_read_only_in_the_page_browser_is_never_read_plainly(js, reader):
    reader.page_only = True
    await _owed(3)
    async with texts_first.alongside(OWNER, -1, polite.make()) as work:
        assert work is None, "no worker for a group no plain request can read"
        turn = asyncio.create_task(_board_turn(reader.order))
        await _until(lambda: "board:begun" in reader.order)
        await turn
    # not owed to the plain step either (PRD 39.6, 2026-12-08): its text is the browser queue's
    assert reader.order == ["board:begun", "board:done"] and await _still_owed() == 0


async def test_with_no_owed_text_the_boards_go_on_as_before(js, reader):
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await session.commit()
    async with texts_first.alongside(OWNER, -1, polite.make()) as work:
        # 3.0.0 (PRD 28.5u): a worker looks beside the boards for texts that come in during the night
        assert work is not None and work.filled == 0
        await asyncio.wait_for(_board_turn(reader.order), 5)
    assert reader.order == ["board:begun", "board:done"]


async def test_the_nights_number_of_texts_is_kept(js, reader):
    await _owed(5)
    async with texts_first.alongside(OWNER, 2, polite.make()):
        turn = asyncio.create_task(_board_turn(reader.order))
        await _until(lambda: "board:begun" in reader.order)
        await turn
    assert [e for e in reader.order if e.startswith("text:")] and await _still_owed() == 3
    assert reader.order.index("board:begun") == 2, "two texts, the night's number, and then the board"


async def test_the_read_of_the_boards_reads_the_owed_texts_beside_them(js, reader, monkeypatch):
    """`actions.read_boards` runs the texts' worker for the length of the boards' read, with the night's number."""
    asked = []

    class Beside:
        def __init__(self, owner, number, fetch):
            asked.append((owner, number))

        async def __aenter__(self):
            return None

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(texts_first, "alongside", Beside)

    async def none(session, owner, employers):
        return [], {}

    monkeypatch.setattr(actions.site_reads, "plan", none)
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await actions.read_boards(session, None, {"owner": OWNER, "details_per_night": 7})
    assert asked == [(OWNER, 7)]


async def test_a_text_in_flight_when_the_block_ends_is_finished_and_stored_and_nothing_new_starts(js, reader):
    """The block's end cancelled every worker, so a text fetched but not yet committed was rolled back and read again
    by the step after the boards (a second request to the site). Old: the in-flight text is lost. New: the item in
    flight finishes (fetch and commit) and the worker starts nothing new."""
    await _owed(3)
    started, release = asyncio.Event(), asyncio.Event()
    asked: list[str] = []

    async def detail(fetch, board, posting):
        asked.append(posting["ext_id"])
        started.set()
        await release.wait()
        return {"text": f"The whole posting for {posting['title']}. " * 20}

    reader.detail = detail
    block = texts_first.alongside(OWNER, -1, polite.make())
    work = await block.__aenter__()
    await asyncio.wait_for(started.wait(), 5)  # one text is in flight, not yet saved
    ending = asyncio.create_task(block.__aexit__(None, None, None))  # the block ends
    while not work.closing:  # the loop turns until the block's end has begun; no wall-clock wait
        await asyncio.sleep(0)
    for _ in range(20):  # and a few turns more: the waiting workers are cancelled and the end waits on the one left
        await asyncio.sleep(0)
    assert not ending.done(), "the block waits for the item in flight"
    release.set()
    await asyncio.wait_for(ending, 5)
    assert len(asked) == 1, "nothing new started after the block's end"
    assert await _still_owed() == 2, "the one text in flight was stored"
