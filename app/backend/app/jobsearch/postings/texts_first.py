"""Owed posting texts go before a job system's next new board read (the owner, 2026-12-08: "yes, A and B"; the
Kanban rule of 2026-12-03, docs/PRD.md 28.5k: "the card more to the right goes first before starting new work. So in
this case, leads we already have go before new reads.").

A posting the code gates let through that has no text yet (`index.needing_text`) is a lead the app already holds; a
new board's listing is new work. The text step used to run last, after the whole night's boards, and got the seconds
the boards left (4 to 7 on five of six nights: 12,427 texts owed on 2026-12-08, none filled). Now, while the night's
boards are read, one worker per job system with owed texts reads them beside the boards, through the one mechanism
the browser queue's items use (`fetch/groups.py`): the worker is a taker (`groups.set_ready("texts", ...)`) that
reports the groups it has a text ready in, and it takes each group's lease as a batch (`site_turn`, `BATCH`), which
a board's turn stands back for and is handed after (`ready_for`, `_Lease`). So a board's turn of a group does not
start while one of the group's owed texts could run now, a board in flight is never cut, and a turn keeps its own
deadline. Texts and browser items share the one note per taker and the one bound (`YIELD_SECONDS` of a free lease
nobody takes): a board's turn stands back while either taker has something ready, and boards have no minimum share.

What could run now: the group's reader can be asked by a plain request (not a job system read only in the page
browser), the board's host and its job system are neither stopped nor resting (`index.held_off`), the posting is one
`needing_text` selects, the read's time is not out, and the night's number of texts (`details_per_night`) is not
spent. A group with nothing that could run now reports nothing, so its boards go on; the worker looks again after
`LOOK_AGAIN` seconds. Every pace, refusal, rest, stop, robots, VPN and page-browser-only rule is the fetcher's and
holds as it did: the worker reads through the same `fill_details_told` the step after the boards does. A worker
is made for every job system a plain request can read, whatever it owes at the block's start, and looks again every
`LOOK_AGAIN` seconds until the block is over (3.0.0: a posting a board read stores in the night, once the filter lets it
through, is owed from then); a slice holds a group's lease no longer than `groups.YIELD_SECONDS` before it hands it
back at a posting boundary (`_read_slice`). At the block's end a worker in the middle of a text finishes it (its
fetch and its commit) and starts nothing new, the owner's rule for a block's end; a waiting worker is cancelled.
That step stays, for what is left (an employer's own pages, a group no
worker took, the postings of the night's last filter) and for a read begun again after a restart.
"""

import asyncio
import contextlib
import logging
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.jobsearch import adapters
from app.jobsearch.fetch import groups, polite
from app.jobsearch.models import JobPosting
from app.jobsearch.postings import board_log, list_text, read_progress
from app.jobsearch.postings import index as postings
from app.jobsearch.work import functions

log = logging.getLogger(__name__)

#: The taker's name in `groups.set_ready` (one note per taker; the browser queue's takers have their own).
TAKER = "texts"
#: The postings of one group asked for at a time.
SLICE = 20
#: The postings read under one hold of the group's lease: after each, a hold longer than `groups.YIELD_SECONDS` is
#: handed back, so a board's turn waits no longer than the Kanban rule's bound (found 2026-12-09: a slice of 20 held a
#: lease 2.3 h while its boards waited about 4 h).
CHUNK = 1
#: How long a group with owed texts that cannot run now waits before it looks again (seconds).
LOOK_AGAIN = 120.0
#: How often the note of what is ready is said again, inside the note's life (`groups.READY_TTL`).
KEEP_NOTE = groups.READY_TTL / 3


def readable_groups(systems: set[str]) -> list[str]:
    """The job-system groups a plain request can read the texts of, from the systems (`ats`) of the owed postings: the
    app has a reader for it, and it is not read only in the page browser (its postings are read by a person-like visit,
    never by a plain request)."""
    out = []
    for system in sorted(systems):
        adapter = adapters.ADAPTERS.get(system)
        if adapter is not None and not getattr(adapter, "page_only", False):
            out.append(groups.group_of(system, None))
    return out


async def owed_systems(owner: str) -> dict[str, int]:
    """The job systems (`ats`) with texts owed, and how many each owes: the set `needing_text` selects, counted, less
    the postings that wait for their board's read (`list_text`: a job system whose list carries the texts brings them
    with the board, so they are not owed to the one-by-one read until a board read left one without)."""
    async with db.read_session_factory()() as reader:
        waiting = await list_text.waiting_clause(reader, owner)
        rows = await reader.execute(select(JobPosting.ats, func.count()).where(
            *postings.needing_text(owner), *([waiting] if waiting is not None else [])).group_by(JobPosting.ats))
    return {ats: n for ats, n in rows.all() if ats}


class Worker:
    """What the texts' workers of one night share: the owner, the fetcher, how many texts the night may still read, the
    groups with something ready now (`ready`: what the note says), and the tally the night's line is made of."""

    def __init__(self, owner: str, fetch: polite.Fetcher, left: int | None) -> None:
        self.owner, self.fetch, self.left = owner, fetch, left
        self.ready: dict[str, int] = {}
        self.filled = 0
        self.tried = 0
        self.by_reader: Counter = Counter()
        self.unfilled: Counter = Counter()
        self.why: Counter = Counter()  # the unfilled by `<system>:<reason>`
        self.owed = 0
        self.ended = "complete"
        self.closing = False  # the block is over: an item in flight finishes, nothing new starts
        self.flying: set[asyncio.Task] = set()  # the workers in the middle of an item (its fetch and its commit)

    def say_ready(self) -> None:
        """Tell the groups' leases what is ready now (replaces this taker's note)."""
        groups.set_ready(TAKER, {g: n for g, n in self.ready.items() if n > 0})

    def spent(self) -> bool:
        return self.left is not None and self.left <= 0

    def over(self) -> bool:
        return polite.timeup(self.fetch) or self.spent() or self.closing

    @contextlib.contextmanager
    def in_flight(self) -> Iterator[None]:
        """The current worker is in the middle of an item: the block's end waits for it instead of cancelling it."""
        task = asyncio.current_task()
        if task is not None:
            self.flying.add(task)
        try:
            yield
        finally:
            if task is not None:
                self.flying.discard(task)

    async def next_slice(self, system: str, tried: set) -> tuple[list[JobPosting], bool]:
        """The group's next owed postings that could run now, the likeliest first (the order the step after the boards
        keeps), and whether any posting of the group is still owed and not tried tonight (so a group whose boards are
        all stopped is looked at again later, not left). An employer whose board is stopped or resting now
        (`index.held_off`) is passed over, with its postings."""
        blocked: set = set()
        owed = False
        async with db.read_session_factory()() as reader:
            waiting = await list_text.waiting_clause(reader, self.owner)
        while True:
            query = select(JobPosting).where(*postings.needing_text(self.owner), JobPosting.ats == system)
            if waiting is not None:
                query = query.where(waiting)
            if tried:
                query = query.where(JobPosting.id.not_in(tried))
            if blocked:
                query = query.where(JobPosting.employer_id.not_in(blocked))
            query = query.order_by(*postings.never_read_first(), JobPosting.fit_prob.desc().nulls_last(),
                                   JobPosting.first_seen).limit(SLICE)
            async with db.read_session_factory()() as reader:  # a reader's session: no writer's turn for a read
                rows = list((await reader.scalars(query)).all())
                employers = await postings._employers_of(reader, rows)
            if not rows:
                return [], owed
            owed = True
            runnable = [r for r in rows if (e := employers.get(r.employer_id)) is not None
                        and postings.held_off(e) is None]
            if runnable:
                return runnable, True
            blocked.update(r.employer_id for r in rows)


async def _group(work: Worker, system: str) -> None:
    """One job system's texts, a slice at a time: the note says the group has one ready while a slice can go now, the
    slice is read (`fill_details_told`, which takes the group's lease site by site as batches), and the note is taken
    back when none can."""
    group = groups.group_of(system, None)
    tried: set = set()
    async with db.session_factory()() as session:
        while not work.over():
            slice_, owed = await work.next_slice(system, tried)
            if not slice_:
                work.ready.pop(group, None)
                work.say_ready()
                # Nothing owed, or some owed and none could run now: its boards go on. Look again later, until the
                # block is over: a board read in the night stores postings whose texts are owed from then (found
                # 2026-12-09: a worker that returned for good left them to the step after the boards).
                await asyncio.sleep(LOOK_AGAIN)
                continue
            work.ready[group] = len(slice_)
            work.say_ready()
            reserved = 0
            if work.left is not None:
                # The night's number is reserved here, with no await between the check and the take, and what is not
                # read is given back below: workers of other groups see only what is left (found 2026-12-11: each
                # saw all of it and read its own slice, up to workers x SLICE over `details_per_night`).
                reserved = min(len(slice_), max(work.left, 0))
                work.left -= reserved
                slice_ = slice_[:reserved]
                if not slice_:
                    work.ready.pop(group, None)
                    work.say_ready()
                    break
            session.add_all(slice_)
            tried.update(row.id for row in slice_)
            # The slice holds the group's lease for all its sites, so no board's turn is handed it between two sites'
            # batches; the reads inside take no second one (`site_turn`: a lease of the group held is the group's). A
            # hold longer than the group's yield bound is handed back at a posting boundary (`_read_slice`).
            try:
                told = await _read_slice(work, session, group, system, slice_, session.commit)
            except groups.TurnTimeUp:
                if work.left is not None:
                    work.left += reserved
                return  # the read's time ran out before the group's lease came: nothing was read
            except BaseException:
                if work.left is not None:
                    work.left += reserved
                raise
            work.filled += told.filled
            work.by_reader.update(told.by_reader)
            work.unfilled.update(told.unfilled)
            work.why.update(told.why)
            reached = len(slice_) - told.unfilled.get("timeup", 0)
            work.tried += reached
            work.owed = max(work.owed, work.tried)  # texts that came in during the night are owed too
            if work.left is not None:
                work.left += reserved - reached  # the reserved texts not read are given back
            board_log.texts_slice(filled=told.filled, by_reader=told.by_reader, left=max(work.owed - work.tried, 0))
            await read_progress.note_details(session, reached)
            await session.commit()
    work.ready.pop(group, None)
    work.say_ready()


async def _read_slice(work: Worker, session: AsyncSession, group: str, system: str,
                      slice_: list[JobPosting], save: Callable[[], Awaitable[None]]) -> postings.DetailsTold:
    """The slice's texts, read in chunks under the group's lease. The lease is held for the chunks one after another and
    handed back after a chunk once it has been held longer than `groups.YIELD_SECONDS` (a board's turn waiting for it is
    then handed it, and this slice asks for it again behind that turn): the Kanban rule's yield is bounded, whatever the
    pace makes a slice last. The read's time running out before the lease comes back leaves the rest unread (`timeup`);
    before the first chunk it raises `groups.TurnTimeUp`, as a lease that never came does.
    `save` is the owner's commit of the session (a service flushes; the caller that owns
    the transaction commits): called after each chunk."""
    total = postings.DetailsTold()
    rest = list(slice_)
    while rest:
        handed_back = False
        try:
            async with groups.site_turn(group, f"texts:{system}", groups.BATCH,
                                        deadline=getattr(work.fetch, "deadline", None)):
                took = groups.now()
                while rest:
                    chunk, rest = rest[:CHUNK], rest[CHUNK:]
                    with work.in_flight():  # the block's end lets this item finish, fetch and commit
                        told = await postings.fill_details_told(session, work.fetch, chunk)
                        total.filled += told.filled
                        total.by_reader.update(told.by_reader)
                        total.unfilled.update(told.unfilled)
                        total.why.update(told.why)
                        await save()  # saved here: no write turn is held while the lease waits
                    if rest and work.closing:
                        total.unfilled["timeup"] += len(rest)  # given back: nothing new starts after the block's end
                        rest = []
                        break
                    if rest and groups.now() - took > groups.YIELD_SECONDS:
                        handed_back = True
                        break
        except groups.TurnTimeUp:
            if len(rest) == len(slice_):
                raise
            total.unfilled["timeup"] += len(rest)
            break
        if handed_back:
            # The lease is free: the note is taken back for a moment, so the board's turn that stood back for these
            # texts is handed it now (a note that stayed would make it stand back again, and this worker would retake
            # the lease at once), then said again: the rest of the slice asks for the lease behind that turn.
            work.ready.pop(group, None)
            work.say_ready()
            work.ready[group] = len(rest)
            work.say_ready()
    return total


async def _keep_note(work: Worker) -> None:
    """The note says what is ready until the block ends: said again inside its life, so a group is never forgotten
    between two slices."""
    while True:
        await asyncio.sleep(KEEP_NOTE)
        work.say_ready()


@contextlib.asynccontextmanager
async def alongside(owner: str, details_per_night: int, fetch: polite.Fetcher) -> AsyncIterator[Worker | None]:
    """For the length of the block (the night's boards), the texts of every readable job system's owed postings are read
    beside them, group by group, ahead of the group's next board turn. Yields the worker (or None when nothing is owed
    or the night's number is 0). At the block's end a worker in the middle of an item finishes that item (its fetch and
    its commit) and starts nothing new; a worker that is waiting is cancelled; the note is taken back and the night's
    `texts.first` line is said."""
    left = postings.pages_left(details_per_night, 0)
    if left is not None:
        left = max(0, left - await read_progress.details_before())
    owed_by = {} if left == 0 else await owed_systems(owner)
    # One worker for every job system a plain request can read, whatever it owes now: a board read in the night stores
    # postings whose texts are owed from then, and a system with nothing owed at the block's start has its worker look.
    systems = [] if left == 0 else [s for s in sorted(adapters.ADAPTERS)
                                    if groups.group_of(s, None) in readable_groups({s})]
    if not systems:
        yield None
        return
    work = Worker(owner, fetch, left)
    work.owed = sum(owed_by.get(s, 0) for s in systems)
    async with db.session_factory()() as session:
        await read_progress.set_details_total(session, work.owed)
        await session.commit()
    # Said before the first board turn can ask: every group with an owed text reads as ready until its worker has looked
    # (a group whose texts cannot run now is taken back at its worker's first look), so no board of it begins first.
    work.ready = {groups.group_of(s, None): owed_by[s] for s in systems if owed_by.get(s)}
    work.say_ready()
    tasks = [asyncio.ensure_future(_tagged(work, s)) for s in systems]
    tasks.append(asyncio.ensure_future(_keep_note(work)))
    try:
        yield work
    finally:
        work.closing = True
        for task in tasks:
            if task not in work.flying:  # a worker waiting (lease, LOOK_AGAIN, between items) is cancelled
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        work.ready.clear()
        work.say_ready()
        if polite.timeup(fetch) or work.spent():
            work.ended = "deadline" if polite.timeup(fetch) else "number"
        board_log.texts_first(owed=work.owed, filled=work.filled, by_reader=work.by_reader, unfilled=work.unfilled,
                              why=work.why, left=max(work.owed - work.tried, 0), ended_by=work.ended)


async def _tagged(work: Worker, system: str) -> None:
    """A group's worker as the night's function `reading_role_pages` (the step after the boards is tagged the same), its
    failure logged and no more: the night's boards go on, and the step after them reads what is left."""
    try:
        with functions.doing(functions.READING_ROLE_PAGES):
            await _group(work, system)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("reading the texts of %s ahead of its boards failed; its boards go on", system)
        work.ready.pop(groups.group_of(system, None), None)
        work.say_ready()
