"""The posting index (docs/PRD.md 28.8 and 28.9): every posting read from an employer's board, kept with when it was
first seen (and closed, when the app found it gone), every link it appeared under, and the system's own id. First
seen is the date the app trusts: a repost resets the employer's date, not ours.

`refresh` reads the due employers' boards through their adapters (the adapters package) and brings the index up to
date; every read is checked (28.7): a refusal, a changed shape, or a board that had roles and suddenly answers none is
a fault on the employer, never a silence. Reads run side by side, `READ_AT_ONCE` of them, and the fetcher keeps each
host to one request at a time at its pace and each job system to `polite.PLATFORM_AT_ONCE` a pace (docs/PRD.md 28.17);
writes run one at a time in the caller's session.

A job system that can be asked for less than its whole board (`Adapter.filters`) is asked for the owner's places and,
between full reads, for what is new (docs/PRD.md 39.5): `plan` makes the question from the owner's work location gate
and the employer's last full read, and the listing says what was asked (`Listing.asked`). The board is read in full,
the owner's places and all that is new or not, once a week and on the first night after the owner's places (or the
employer's board) change (39.24), because a read of only what is new never returns an old posting and so cannot say one
has gone.

`store` is the one place a read's postings are put in the index: the adapters' reads here and the reads of a site's own
saved skill (`site_reads.py`) both end in it. A posting a read did not return is left as it is: nothing closes it
here, and whether it is still up is asked when its role goes to apply (the owner, 2026-11-24)."""

import asyncio
import contextlib
import hashlib
import json
import logging
import math
import time
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass
from dataclasses import field as dc_field
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple
from urllib.parse import urlsplit

import httpx
from sqlalchemy import and_, case, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app import db
from app.jobsearch import adapters, as_read, ats, judged, off_turn, posting_link, stages
from app.jobsearch.adapters import Ask, Asked, Wanted
from app.jobsearch.adapters.feeds import FeedAdapter
from app.jobsearch.employers import resolve
from app.jobsearch.fetch import fault, groups, host_stops, polite
from app.jobsearch.fetch.polite import Fetcher, Refused, Rested, RobotsRefused, tapping, timeup
from app.jobsearch.measures.pay_place import Gates, match_key, says_no_place
from app.jobsearch.models import Employer, JobPosting, Opportunity, posting_of_a_role_given_up
from app.jobsearch.postings import (
    board_log,
    dates,
    group_board,
    hold,
    list_text,
    person_read,
    raw_copies,
    read_progress,
    role_postings,
    this_posting,
    whole,
)
from app.jobsearch.postings.coop import Cooperate
from app.jobsearch.profile.schema import FULL_READ_EVERY_DAYS
from app.jobsearch.states import FetchKind
from app.jobsearch.work import clock as time_clock
from app.jobsearch.work import functions, hours, queue
from app.sites import feed_read, robots_refused

log = logging.getLogger(__name__)

#: Boards, descriptions and places read at once (docs/PRD.md 28.17). It sets how many reads are begun side by side and
#: no more: the fetcher decides how many of them are asking at any moment, one request at a time to a host, at a request
#: a second to it, and at most `polite.PLATFORM_AT_ONCE` requests a second (and open at once) to the hosts of one
#: platform. So the width is for the time the reads spend waiting on other sites' answers and on their turns, never for
#: pressing any one site. It was 4; 24 is past where a wider read stopped being faster on a real set of boards (the
#: platforms' own limit is then what a night waits for).
READ_AT_ONCE = 24
#: How many postings' pages `read_role_details` keeps in one writer's turn: a page kept is a posting, a raw row, a
#: cleansed copy and their pointers, a small slice of the one writer's turn each, which adds up over the many a pull
#: takes (more when the other handlers are writing too). The turn is let go between batches.
DETAILS_WRITE_BATCH = 8
#: What `_read` answers for a board, and `read_places` for a page, the night's time ran out before it was begun:
#: neither a listing nor an error.
NOT_BEGUN = object()


class _Late(Exception):
    """The read's end and its grace have passed with reads still going (`finished_first`)."""


#: The fields an adapter gives that the index keeps as they last read.
FIELDS = ("title", "location", "work_mode", "comp", "comp_min", "comp_max", "url", "apply_url", "department")
#: The fields that hold a posting's link: stored with only what names the posting (`posting_link.clean`).
LINK_FIELDS = ("url", "apply_url")


#: What one slice of a board's save holds (`store` with `sliced`): the postings it looks at, and the rows it writes (new
#: postings, raw copies and cleansed copies), whichever is reached first. The shape's own constants, not settings: a
#: slice is a few statements, committed before the next begins.
SLICE_SEEN, SLICE_ROWS = 40, 20
#: How many postings one page of a read of a source's postings holds: an ORM load is never more than this many rows (a
#: short statement keeps the loop free).
PARTITION = 250

#: What an employer's note says when its last read answered none of the roles it had.
EMPTY_NOTE = "had {before} open roles, and this read answered none"
STILL_EMPTY_NOTE = "its roles were closed after reads that answered none, and this read answered none too"


def empty_note(before: int) -> str:
    """The note of a read that answered none: what it had, or (its roles already closed by the read before) that it
    is still answering none."""
    return EMPTY_NOTE.format(before=before) if before else STILL_EMPTY_NOTE


def was_empty(employer: Employer) -> bool:
    """Whether the employer's last read answered none of the roles it had."""
    return employer.fetch_ok is False and employer.fetch_kind == FetchKind.EMPTY


#: What a failed read says about the site's skill (docs/PRD.md 29.4): see `fault.BREAKS`.
BREAKS = fault.BREAKS


def fault_kind(exc: Exception) -> FetchKind:
    """Which kind of failed read this is (`fault.judge`). One 429 and a timeout are `network`: a read tomorrow tries
    again, and the skill that works is not retired for them."""
    return fault.judge(exc).fetch_kind


#: A board that has filters is read in full every `Settings.full_read_every_days` days (6.5 until the owner sets
#: another: half a day short of a week, so a night's clock a few minutes ahead of last week's never makes it eight), and
#: the first night after its places change (docs/PRD.md 39.24).


def read_key(employer: Employer, wanted: Wanted | None) -> str:
    """A short fingerprint of what a full read of this employer's board asks for: the job system and address of the
    board, and the owner's places and ways of working. It is kept on the employer when a full read ends
    (`Employer.read_asked`), and a night's read is a full one when it no longer matches."""
    # Whether a probe confirmed the address is not part of which board it is (`resolve.board_key`).
    board = {k: v for k, v in resolve.address(employer.board).items() if k != "confirmed"}
    asked = [employer.ats, board, wanted.fingerprint if wanted is not None else ""]
    return hashlib.sha1(json.dumps(asked, sort_keys=True).encode()).hexdigest()[:16]


def plan(employer: Employer, wanted: Wanted | None, now: datetime, posted_within_days: int = 1,
         words: tuple[str, ...] = (), full_read_every_days: float = FULL_READ_EVERY_DAYS) -> Ask:
    """What tonight's read of this employer's board asks for (docs/PRD.md 39.5 and 39.24). The owner's places always.
    What is new only between full reads: the board is read in full when it never was, when the owner's places (or the
    board) have changed since its last full read, and every `full_read_every_days` days (the owner's); otherwise the
    question is the postings of the days
    since that read, with half a day to spare, and never fewer days than the owner's Posted within. The owner's search
    words (`words`) go with every ask: a job system that can be searched reads those searches."""
    last = employer.read_full_at
    if last is None or employer.read_asked != read_key(employer, wanted):
        return Ask(wanted, words=words)
    since = now - last  # a clock that went back is a full read too
    if not timedelta(0) <= since < timedelta(days=full_read_every_days):
        return Ask(wanted, words=words)
    return Ask(wanted, words=words, new_days=max(math.ceil(since.total_seconds() / 86400 + 0.5), posted_within_days))


def needs_a_read(employer: Employer, now: datetime) -> bool:
    """Whether the board was not fetched in the last day: such a board goes before one fetched within it, so a board
    skipped tonight leads tomorrow."""
    return employer.fetched_at is None or employer.fetched_at < now - timedelta(days=1)


def nights_unread(employer: Employer, now: datetime) -> float:
    """How many owner days since the board was last read (`inf` for one never read): the boards unread longest start
    first, so a job system whose night covers only some of its boards rotates through all of them (PRD 28.17).
    `fetched_at` is stamped by every board that was begun (a failed read too, never by one the night cut before it
    began), so a failed board is behind the others like any read one, not at their head every night."""
    if employer.fetched_at is None:
        return float("inf")
    return float(max((hours.day_of(now) - hours.day_of(employer.fetched_at)).days, 0))


def group_of(employer: Employer) -> str:
    """The read group of an employer's board: its job system's (`fetch/groups.py`)."""
    return groups.group_of(employer.ats, None)


def validator_to_send(employer: Employer, now: datetime,
                      full_read_every_days: float = FULL_READ_EVERY_DAYS) -> dict | None:
    """The validator a board's list is asked with tonight (docs/PRD.md 28.8b): the one its host sent with the last full
    read, until that read is `full_read_every_days` old. The periodic full read never sends one, so a host whose
    validator lies is corrected at least that often; a clock that went back is a full read too."""
    held = employer.read_validator
    if not isinstance(held, dict) or not held.get("url") or not (held.get("etag") or held.get("modified")):
        return None
    try:
        since = now - datetime.fromisoformat(str(held.get("at")))
    except ValueError:
        return None
    return held if timedelta(0) <= since < timedelta(days=full_read_every_days) else None


def board_link(employer: Employer) -> str | None:
    """The address the board is read at, the one its stops are kept under."""
    return ats.board_url(employer.ats, employer.board)


def held_off(employer: Employer) -> str | None:
    """Why this board's host or job system is stopped or rested now, else None: asked of the stops already on record,
    with no request and no wait, so a board that cannot be read is left unread at once (PRD 28.5a)."""
    link = board_link(employer)
    return host_stops.stopped_reason(link) if link else None


def held_until(employer: Employer) -> datetime | None:
    """When the pause that holds this board's host ends, else None (not paused, or stopped for good). A first refusal
    pauses a board to the refusal plus 24 hours and then the first ticked hour at or after that instant, which may fall
    inside a block: the board is read again then, in that block (the owner, 2026-11-28; docs/PRD.md 25.14)."""
    link = board_link(employer)
    return host_stops.stop_ends(link) if link else None


def mark_end(fetch: Fetcher, result: Any) -> None:
    """Note on a read's listing whether the night's time was out when the read ended (`ran_out`): a board is judged cut
    short by the night's time from this, never from the clock when it is saved, which moves on while the other boards
    are written (deep review 2, item 34, the owner, 2026-12-07)."""
    listing = result[1] if isinstance(result, tuple) and len(result) > 1 else None
    if listing is None or listing is NOT_BEGUN:
        return
    try:
        # a read that stopped for the time says so in its note, though the clock at its end may be ahead of the deadline
        listing.ran_out = timeup(fetch) or adapters.TIME_RAN_OUT in (getattr(listing, "note", None) or "")
    except (AttributeError, TypeError):  # a stand-in that takes no marker is judged by the clock, as it was
        pass


def ran_out(fetch: Fetcher, listing: Any) -> bool:
    """Whether the night's time ran out as this listing's read ended (`mark_end`); a listing with no mark is judged by
    the clock now."""
    marked = getattr(listing, "ran_out", None)
    return marked if isinstance(marked, bool) else timeup(fetch)


async def _read(fetch: Fetcher, employer: Employer, gate: asyncio.Semaphore, ask: Ask | None = None,
                night: groups.Night | None = None, validator: dict | None = None,
                clock: dict[uuid.UUID, board_log.Clock] | None = None,
                whose: dict[uuid.UUID, str] | None = None, named: dict[uuid.UUID, str] | None = None):
    """One board's read (`_read_board`), with its clock kept for the night log (`clock`, by the employer's id). A board
    left unread says why in the fourth place of the result (`board_log.NOT_BEGUN_REASONS`)."""
    clk = clock.setdefault(employer.id, board_log.Clock()) if clock is not None else None
    outcome = "failed"
    # the board's own read: tagged `reading_sites`, with its cost kept for its line (`Clock.cost`), and one time span
    with functions.doing(functions.READING_SITES, item=board_log.employer8(employer.id)) as acc, (
            time_clock.span(functions.READING_SITES)):
        try:
            result = await _read_board(fetch, employer, gate, ask, night, validator, clk, whose, named)
            mark_end(fetch, result)
            outcome = functions.board_outcome(result, NOT_BEGUN)
            return result
        finally:
            if clk is not None:
                clk.stop()
            if acc is not None:
                got = acc.close(outcome)
                if clk is not None:
                    vars(clk)["cost"] = got  # the board.read line carries it: kb, loads, reqs, outcome


def _unread(why: str | None, reason: str) -> str:
    """The reason a board is left unread: a rest or a stop that held it says which, else `reason`."""
    return reason if not why else "rest" if host_stops.is_rest(why) else "stop"


def _told(employer: Employer, exc: BaseException, whose: dict[uuid.UUID, str] | None,
          named: dict[uuid.UUID, str] | None = None) -> fault.Whose:
    """Whose fault a board's failed read was (`fault.judge`), counted in the night's tally and kept for the fault told
    of the board (`whose`, by the employer's id; `named` keeps the refusal's class name, which `where.retire_broken`
    reads to tell a page that can never be read this way from a refusal tonight)."""
    faulty = fault.judge(exc).whose
    fault.count(faulty)
    if whose is not None:
        whose[employer.id] = faulty.value
    if named is not None:
        named[employer.id] = type(exc).__name__
    return faulty


async def _read_board(fetch: Fetcher, employer: Employer, gate: asyncio.Semaphore, ask: Ask | None,
                      night: groups.Night | None, validator: dict | None, clk: board_log.Clock | None,
                      whose: dict[uuid.UUID, str] | None = None, named: dict[uuid.UUID, str] | None = None):
    adapter = adapters.ADAPTERS[employer.ats]
    # A board that is rested or stopped, or that the night's end has passed, takes no turn and no place: it is left for
    # the next read, its items waiting, no try used (found live, 2026-11-29: a part was still queued behind a rested
    # job system's boards half an hour after the night's end).
    if timeup(fetch):
        return employer, NOT_BEGUN, None, "timeup"
    if why := held_off(employer):
        return employer, NOT_BEGUN, why, _unread(why, "stop")
    try:
        turn = (night.turn(group_of(employer), str(employer.id), deadline=getattr(fetch, "deadline", None))
                if night is not None else contextlib.nullcontext())
        async with turn, gate:
            if clk is not None:
                clk.turn()
            if timeup(fetch):  # the night ran out of time before this board was begun: it waits for the next read
                return employer, NOT_BEGUN, None, "timeup"
            if why := held_off(employer):  # a rest or stop that came while it queued
                return employer, NOT_BEGUN, why, _unread(why, "stop")
            try:
                if person_read.page_of(employer) is not None:  # marked by the owner: read like a person, on its page
                    got = await person_read.read(fetch, employer)
                    if night is not None and got is not None:  # the visit's page loads are tomorrow's plan (2.58.5)
                        night.pacer(group_of(employer)).done += int(getattr(got, "requests", 0) or 0)
                        night.boards_done[group_of(employer)] += 1
                    return employer, NOT_BEGUN if got is None else got, None, "browser" if got is None else None
                if ask is not None:  # a job system with filters, asked for what the owner's settings want (`plan`)
                    return employer, await adapter.read_asked(fetch, employer.board or {}, ask), None, None
                token = feed_read.VALIDATOR.set(validator)
                try:
                    return employer, await adapter.read(fetch, employer.board or {}), None, None
                finally:
                    feed_read.VALIDATOR.reset(token)
            except Rested as exc:  # the host or its job system rests to the next off hours: this board is left unread
                # Only the site asking for a rest is a rest. The job system's turn that did not come, the scan that came
                # first and the app's own record of a rest turned the request away: nothing was asked, so the board is
                # left unread for the clock's reason ("late"), never counted as a rest (`fault.judge`).
                faulty = _told(employer, exc, whose, named)
                return employer, NOT_BEGUN, str(exc), "rest" if faulty is fault.Whose.SITE_LIMITED else "late"
            except (Refused, adapters.AdapterError, httpx.HTTPError, ValueError) as exc:
                _told(employer, exc, whose, named)
                return employer, None, str(exc) or exc.__class__.__name__, fault_kind(exc)
            except Exception as exc:  # an adapter doing something unforeseen fails its own board, never the night
                log.warning("reading %s's board failed unexpectedly", employer.name, exc_info=True)
                _told(employer, exc, whose, named)
                return employer, None, str(exc) or exc.__class__.__name__, fault_kind(exc)
    except groups.NightBusy as busy:  # an owner's try met the night's read of this job system: left unread, said
        return employer, NOT_BEGUN, str(busy), "night_busy"
    except groups.TurnTimeUp:  # its turn did not come before the night's end: nothing of it was read
        return employer, NOT_BEGUN, None, "timeup"


#: How long after the read's end the reads still going are waited for (seconds); then each is cut off and handed over as
#: not begun, so a part returns by the night's end however a read holds (a lease, a pace, a hung answer).
CUT_GRACE_SECONDS = 60.0


async def finished_first(reads: list[Awaitable], session: AsyncSession, *, until: float | None = None,
                         cut: Callable[[int], Any] | None = None,
                         after: Callable[[], Awaitable[None]] | None = None) -> AsyncIterator[tuple[int, Any]]:
    """The results of `reads` as each finishes, each with its place in `reads`: a night's read stores a board as soon as
    it is read, so the listings of every board are not all held in memory at once (docs/PRD.md 28.17): a read's
    result is let go once it is handed over, and only the reads still going are kept, to be cancelled if the caller
    stops first.

    The reads run beside the caller's own database work in `session` and hold none of its transactions
    (`db.detached`). Before each wait for the next one (and once the last is handed over), what the caller wrote is
    saved and its transaction released (`db.release_if_free`): a board's rows are held while that board is written,
    never while the others are read.

    `until` (a `time.monotonic()` moment, the read's end) and `cut`: once `CUT_GRACE_SECONDS` past `until` the reads
    still going are cancelled and each is handed over as `cut(place)` (its board is not begun, its items wait for the
    next read), so the caller returns by the night's end.

    `after`, when given, is awaited each time the caller comes back for the next result, before the session is let go:
    it is where the caller notes the board it has just saved (its counts, the site as read), so a read that is killed
    while the next board is being read has lost at most that board (the owner, 2026-11-29: "Save each board as it's
    read rather than at the end, so a crash or the night's end loses nothing"). It never ends the read: a failure in it
    is logged."""

    async def numbered(place: int, read: Awaitable) -> tuple[int, Any]:
        return place, await read

    async def next_done() -> tuple[int, Any]:
        if until is None or cut is None:
            return (await done.get()).result()
        left = until + CUT_GRACE_SECONDS - time.monotonic()
        if not done.empty():  # a read that has finished is handed over, however late
            return done.get_nowait().result()
        if left <= 0:
            raise _Late
        try:
            return (await asyncio.wait_for(done.get(), left)).result()
        except TimeoutError:
            raise _Late from None

    def watch(task: asyncio.Task[tuple[int, Any]]) -> asyncio.Task[tuple[int, Any]]:
        task.add_done_callback(done.put_nowait)
        task.add_done_callback(going.discard)
        return task

    loop = asyncio.get_running_loop()
    # A finished task holds its result, so no list of all the tasks is kept (nor given to `asyncio.as_completed`, which
    # keeps what it is given): the tasks not yet finished, and a queue that hands each over as it finishes.
    done: asyncio.Queue[asyncio.Task[tuple[int, Any]]] = asyncio.Queue()
    going: set[asyncio.Task[tuple[int, Any]]] = set()
    for place, read in enumerate(reads):  # (the name is the place: no map of tasks)
        going.add(watch(loop.create_task(numbered(place, read), name=str(place), context=db.detached())))
    count = len(going)
    try:
        handed = 0
        while handed < count:
            await _after(after)
            await db.release_if_free(session)
            try:
                yield await next_done()
                handed += 1
            except _Late:
                late = sorted(int(t.get_name()) for t in going)
                for task in list(going):
                    task.cancel()
                going.clear()
                for place in late:
                    yield place, cut(place)  # type: ignore[misc]
                    handed += 1
                    await _after(after)
                    await db.release_if_free(session)
        await _after(after)
        await db.release_if_free(session)
    finally:
        for task in list(going):
            task.cancel()


async def _after(after: Callable[[], Awaitable[None]] | None) -> None:
    """Run `finished_first`'s `after` note; a failure in it is logged and the read goes on (it is bookkeeping)."""
    if after is None:
        return
    try:
        await after()
    except Exception:
        log.exception("noting the board just saved failed; the read goes on")


def due(employers: list[Employer]) -> list[Employer]:
    """The employers whose board can be read: a system with an adapter, a whole board address, not gated. A partial
    address (a link to one job) waits for the read's first step to complete it, instead of failing every night."""
    return [e for e in employers if e.ats in adapters.ADAPTERS and ats.complete(e.ats, e.board) and not e.gated]


async def open_on_system(session: AsyncSession, owner: str, source_id: uuid.UUID, system: str | None) -> int:
    """How many postings of the source its own job system's reader holds open: the baseline a whole read of that
    board is compared with. What the employer's site, the owner's browser or the scout gave is not the board's, so an
    `open_roles` that another reader counted (an employer whose own site was read before its guessed board) is no
    baseline for it."""
    return (await session.scalar(select(func.count()).select_from(JobPosting).where(
        JobPosting.owner == owner, JobPosting.employer_id == source_id, JobPosting.ats == system,
        JobPosting.closed_at.is_(None)))) or 0


async def held_and_closed(session: AsyncSession, owner: str, source_id: uuid.UUID, system: str | None) -> bool:
    """Whether the source's board once held postings and holds none open now: a board that answers none then has not
    "nothing to read", it has lost every role it had (`STILL_EMPTY_NOTE`). Nothing closes a posting on a read any more,
    so this is true only of one closed before (a browser read of its page found it gone)."""
    total, opened = (await session.execute(
        select(func.count(), func.count().filter(JobPosting.closed_at.is_(None))).where(
            JobPosting.owner == owner, JobPosting.employer_id == source_id, JobPosting.ats == system))).one()
    return bool(total) and not opened


async def open_within(session: AsyncSession, owner: str, source_id: uuid.UUID, asked: Asked) -> int:
    """How many of the source's open postings a read that asked for only some of its board could have returned
    (`Asked.covers`): the postings in the owner's places, which are the ones the read can speak for. It asks `closed_at`
    alone and not `is_open`: it is the baseline the read compares itself with, what the board had in those places
    whether or not it was being read since (as `site_reads` does for a site)."""
    rows = (await session.execute(select(
        JobPosting.location, JobPosting.work_mode, JobPosting.title, func.count()).where(
        JobPosting.owner == owner, JobPosting.employer_id == source_id, JobPosting.closed_at.is_(None)
    ).group_by(JobPosting.location, JobPosting.work_mode, JobPosting.title))).all()
    return sum(row[3] for row in rows if asked.covers(row))


async def refresh(session: AsyncSession, owner: str, fetch: Fetcher, only: list[Employer] | None = None,
                  now: datetime | None = None, gates: Gates | None = None, posted_within_days: int = 1,
                  words: tuple[str, ...] = (), full_read_every_days: float = FULL_READ_EVERY_DAYS,
                  into: dict | None = None) -> dict:
    """Read every due employer's board and bring the index up to date. Returns what changed and what failed.

    With the owner's `gates`, a board whose job system has filters is asked for the owner's work location and, between
    full reads, for what is new (`plan`); without them every board is read whole. With the owner's search `words`, a job
    system that can be searched reads those searches and not its whole board. `into`, when given, is filled with the
    live `counts` and `faults` as soon as they exist, so a caller that sees the read fail keeps what it had counted."""
    now = now or datetime.now(UTC)
    everyone = list((await session.scalars(
        select(Employer).where(Employer.owner == owner).order_by(Employer.name))).all())
    names = group_board.Names(everyone)  # whose name a board's address carries, for a group's board (2.55.1)
    employers = due(only if only is not None else everyone)
    await read_progress.set_part(session, "built_in", len(employers))
    already = await read_progress.sites_done()  # a read taken up after a restart skips the sites it finished
    total = len(employers)
    employers = [e for e in employers if str(e.id) not in already]
    wanted = Wanted.of(gates)
    asks = {e.id: plan(e, wanted, now, posted_within_days, words, full_read_every_days) for e in employers
            if (gates is not None or words) and getattr(adapters.ADAPTERS.get(e.ats or ""), "filters", False)}
    gate = asyncio.Semaphore(READ_AT_ONCE)
    night = await groups.begin(session, owner, now, [group_of(e) for e in employers])
    by_group: dict[str, list[Employer]] = {}
    for e in employers:
        by_group.setdefault(group_of(e), []).append(e)
    # Tonight's order: the job systems in the night's own order (`Night.sequence`) and the boards inside each
    # (`Night.order`), both drawn anew each night and the same all night; what was never read goes first.
    # (a board not fetched in the last day goes before one fetched within it, so a board skipped tonight leads tomorrow)
    def unread(x: Employer) -> bool:
        return needs_a_read(x, now)

    employers = [e for g in night.sequence(by_group, lambda g: any(unread(x) for x in by_group[g]))
                 for e in night.order(g, by_group[g], unread, lambda x, at=now: nights_unread(x, at))]
    placed: dict[uuid.UUID, tuple[float | None, int]] = {}  # each board's days unread and place in tonight's order
    # A board's place is its place in the day's whole order for its group: a later block, a read taken up after a
    # restart or an `only` read goes on after the boards of that group already recorded today, not from 0 again.
    seats = await board_log.seats(session, owner, hours.day_of(now))
    for e in employers:
        days, g = nights_unread(e, now), group_of(e)
        placed[e.id] = (None if math.isinf(days) else days, seats[g])
        seats[g] += 1
    counts = {"employers": total, "failed": 0, "seen": 0, "new": 0, "closed": 0, "reopened": 0,
              "unread": 0, "cut": 0, "rested": 0, "unchanged": 0}
    pause_ends: list[datetime] = []  # when the pause of each board left unread by a stop that ends is over
    rests: dict[str, None] = {}  # why each board left unread by a rest was (a soft limit, PRD 28.5a), each said once
    faults: list[tuple[int, dict]] = []  # with the employer's place, so they are told in the order the employers are
    if into is not None:
        into.update(counts=counts, faults=faults, rests=rests)
    finished: list[uuid.UUID] = []  # read, to be noted as done once saved (`read_progress`)
    asked_less = 0  # the boards a read asked for less than all of
    # the night log's lines for these boards, and the record of each board's read (`js_board_reads`)
    told = board_log.Reads({g: len(es) for g, es in by_group.items()}, placed, hours.day_of(now))
    clocks: dict[uuid.UUID, board_log.Clock] = {}
    whose: dict[uuid.UUID, str] = {}  # whose fault each failed board's read was, for the fault told of it
    named: dict[uuid.UUID, str] = {}  # the class of each failed board's error, told with its fault

    async def checkpoint() -> None:
        # Each board is noted as it ends (the sites read, the counts so far, the requests made), so a read killed
        # in the next one has lost at most that one. Its line in the night log is written here, once it is saved.
        told.settle(counts, faults)
        await board_log.save(session, owner, told.take())
        await read_progress.note_sites(session, finished)
        await night.save_requests(session, owner)

    # Each board is saved once it is written (`finished_first` releases the session before each wait), so an employer's
    # row is held for the board it is being written for, never while the others are read.
    async for place, (employer, listing, error, kind) in finished_first(
            [_read(fetch, e, gate, asks.get(e.id), night, validator_to_send(e, now, full_read_every_days), clocks,
                   whose, named) for e in employers], session, until=getattr(fetch, "deadline", None),
            cut=lambda place: (employers[place], NOT_BEGUN, None, "timeup"), after=checkpoint):
        if listing is NOT_BEGUN:  # the night's time ran out before it was begun (`_read`); nothing changes
            told.not_begun(group_of(employer), kind)
            counts["unread"] += 1
            if kind == "stop" and (end := held_until(employer)) is not None:
                pause_ends.append(end)  # a pause that ends: the schedule starts the read again then (`ReadBoards`)
            if error and kind != "late":  # a rest that left it unread: said in the night's summary (not the clock's)
                counts["rested"] += 1
                rests[error] = None
            continue
        if not (getattr(listing, "truncated", False) and ran_out(fetch, listing)):
            # a board the block's end cut short is not read: its unread rows wait for the day's next block (a restart's
            # carrying on and the next block both skip the boards noted as finished)
            finished.append(employer.id)
        name, board_id, saved = employer.name, str(employer.id), (dict(counts), len(faults))
        told.begin(group=group_of(employer), ident=employer.id, name=name, system=employer.ats or "",
                   host=board_log.host_of(ats.board_url(employer.ats, employer.board)),
                   reader=getattr(listing, "reader", None) or f"adapter:{employer.ats}", listing=listing,
                   error=error, counts=counts, faults=faults, clock=clocks.pop(employer.id, None),
                   timed_out=ran_out(fetch, listing))
        # One board's save is its own unit, and a fault in it leaves the other boards alone. The board's postings are
        # saved a slice at a time (`store` with `sliced`: each slice is committed, so its rows are held for a slice and
        # not for the board), so the fault unit is the slice, a savepoint of its own inside `store`; what is written
        # about the employer before and after is a savepoint each. No rollback of the session: it would expire every
        # employer it holds, and the next board's read looks at its employer (`_read`).
        try:
            if error is None and getattr(listing, "unchanged", False):
                # The host said "not modified" to the validator sent: a successful read with nothing new. Nothing is
                # stored, closed or counted as empty, and the board's roles stay as they were (docs/PRD.md 28.8b).
                async with session.begin_nested():
                    employer.fetched_at = now
                    employer.fetch_ok, employer.fetch_note, employer.fetch_kind = True, None, None
                    counts["unchanged"] += 1
                    await session.flush()
                continue
            asked = getattr(listing, "asked", None)  # None: the whole board was read
            async with off_turn.reading(session, apart=True) as reader:
                before = await open_on_system(reader, owner, employer.id, employer.ats)
            if error is None and asked is not None:  # a read of some of the board speaks for those postings only
                # Read apart from the writer's turn (`off_turn.reading`); the savepoint below only assigns and flushes.
                async with off_turn.reading(session, apart=True) as reader:
                    before = await open_within(reader, owner, employer.id, asked)
            async with session.begin_nested():
                employer.fetched_at = now
                if error is not None:
                    employer.fetch_ok, employer.fetch_note, employer.fetch_kind = False, error[:500], kind
                    counts["failed"] += 1
                    if kind == FetchKind.REFUSED:  # robots.txt on the system's read route: the system is not read
                        await robots_refused.record(session, owner, error, now)
                    faults.append((place, {"employer": employer.name, "employer_id": str(employer.id),
                                           "why": employer.fetch_note, "kind": kind,
                                           **({"whose": faulty} if (faulty := whose.get(employer.id)) else {}),
                                           **({"exc": exc_name} if (exc_name := named.get(employer.id)) else {})}))
                    if kind == FetchKind.GONE:  # the board is gone: find the employer's system again, never this board
                        resolve.forget(employer, f"its board was gone ({error[:120]}); "
                                           "its job system will be looked for again")
                    continue
                if getattr(listing, "board", None):
                    employer.board = {**(employer.board or {}), **listing.board}
                again = was_empty(employer)
                if asked is not None:
                    asked_less += 1
            await db.release_if_free(session)  # the board's first write is let go before its slices are written
            after = await store(session, owner, listing, source_id=employer.id, ats_name=employer.ats,
                                company=employer.name, now=now, counts=counts, sliced=True,
                                reader=getattr(listing, "reader", None),
                                group=group_board.held(employer, names))
            if after == 0 and not before and employer.ats_found_by == "probe" and not (asked and asked.searched):
                async with off_turn.reading(session, apart=True) as reader:
                    held = bool(await reader.scalar(select(func.count()).select_from(JobPosting).where(
                        JobPosting.owner == owner, JobPosting.employer_id == employer.id,
                        JobPosting.ats == employer.ats)))
                if resolve.is_unproven_guess(employer, held):
                    # A guessed account that has never held a posting and answers none is no board of this employer:
                    # its label is let go, never guessed again, and the job system is looked for anew.
                    why = (f"its guessed {ats.label(employer.ats)} board has never held a posting and answered none; "
                           "its job system will be looked for again")
                    async with session.begin_nested():
                        resolve.forget(employer, why)
                        counts["failed"] += 1
                        faults.append((place, {"employer": name, "employer_id": board_id, "why": why,
                                               "kind": FetchKind.GONE}))
                        await session.flush()
                    continue
            # A read of only what is new answers none on most nights: that is not a board that has gone empty.
            # A board whose roles the read before closed has no baseline, but one still answering none is not healthy.
            # Nor is one that held roles once, has none open now and answers none: it may have been left healthy by the
            # nights before this rule (an employer's own state, `was_empty`, no longer says its last read was empty).
            gone_quiet = False
            if after == 0 and not before and not again and (asked is None or not asked.new_only):
                async with off_turn.reading(session, apart=True) as reader:
                    gone_quiet = await held_and_closed(reader, owner, employer.id, employer.ats)
            emptied = (asked is None or not asked.new_only) and (bool(before) or again or gone_quiet) and after == 0
            within = after  # what the read listed: nothing closes a posting, so a count of what is known is no baseline
            if asked is not None and asked.new_only and (not emptied or again):
                # a read of only what is new lists few: the board's roles are the ones it holds (docs/PRD.md 39.5)
                async with off_turn.reading(session, apart=True) as reader:
                    within = await open_within(reader, owner, employer.id, asked)
            async with session.begin_nested():
                if emptied:
                    employer.fetch_ok, employer.fetch_kind = False, FetchKind.EMPTY
                    employer.fetch_note = empty_note(before)
                    faults.append((place, {"employer": employer.name, "employer_id": str(employer.id),
                                           "why": employer.fetch_note, "kind": FetchKind.EMPTY}))
                else:
                    employer.fetch_ok, employer.fetch_kind = True, None
                    employer.fetch_note = listing.note or (
                        "stopped before the last page" if listing.truncated else None)
                    if listing.truncated and ran_out(fetch, listing):  # cut by the night's time, not a repeat
                        counts["cut"] += 1
                if not emptied or again:  # a first empty read closed nothing: the roles it had are still the baseline
                    employer.open_roles = within
                if (employer.id in asks and not emptied and not listing.truncated
                        and (asked is None or not asked.new_only)):
                    # A full read ended whole: the next is a week on, or when the owner's places (or the board) change.
                    employer.read_full_at, employer.read_asked = now, read_key(employer, wanted)
                if not emptied:  # a list that carries the texts was read: its postings wait for it no longer
                    list_text.note_read(employer, now, whole=(not listing.truncated
                                                              and (asked is None or not asked.new_only)))
                # What the host sent to ask by next night; a read that was cut short or found nothing keeps none.
                kept = getattr(listing, "validator", None)
                employer.read_validator = ({**kept, "at": now.isoformat()}
                                           if kept and not emptied and not listing.truncated else None)
                await session.flush()
        except Exception as exc:
            log.exception("saving the board of %s failed; the slice it failed in is rolled back, the slices before it "
                          "stay saved, and the other boards go on", name)
            # What was counted of the postings stays (it is what was saved); what was counted about the board is undone.
            counts["failed"], counts["cut"] = saved[0]["failed"], saved[0]["cut"]
            del faults[saved[1]:]
            if fault.own_trouble(exc):  # a busy moment, not a bad board: never noted as read, read again
                if employer.id in finished:
                    finished.remove(employer.id)
                counts["unread"] += 1
                continue
            counts["failed"] += 1
            faults.append((place, {"employer": name, "employer_id": board_id,
                                   "why": f"saving its board failed: {type(exc).__name__}: {exc}"[:500],
                                   "kind": "failed"}))
    told.settle(counts, faults)  # the last board's line, if the loop's last checkpoint did not write it
    await board_log.save(session, owner, told.take())
    told.lines("deadline" if timeup(fetch) else "complete")
    await read_progress.note_sites(session, finished)
    await night.save(session, owner)
    log.info("read %d boards in %d requests; %d were asked for less than all of the board (docs/PRD.md 39.5)",
             counts["employers"] - counts["unread"], fetch.requests, asked_less)
    if pause_ends:  # the run says when to start the read again (`ReadBoards.starts_again`)
        await read_progress.note_pause_end(session, min(pause_ends))
    return {**counts, "faults": [told for _, told in sorted(faults, key=lambda f: f[0])], "rests": list(rests),
            "requests": fetch.requests}


def _keeps_places(location: str | None, listed: str) -> bool:
    """Whether a posting keeps the places it holds (`location`) against the place a list gives: a list that gives only
    a count of places ("26 Locations", or another word that is no place) does not take the place of the places the
    posting's own page named (`read_places`), as long as they are at least as many as the count."""
    return raw_copies.keeps_places(location, listed)


async def store(session: AsyncSession, owner: str, listing, *, source_id: uuid.UUID, ats_name: str, company: str,
                now: datetime, counts: dict, company_from_postings: bool = False,
                reader: str | None = None, reader_version: int | None = None, sliced: bool = False,
                group: group_board.Held | None = None) -> int:
    """Bring the index up to date with one whole read of one source: an employer's board (`source_id` is the employer)
    or a site's saved skill (`site_reads.py`: the employer when the site is an employer's, else the site itself). A
    posting is new or known (a closed one reopens, one that was Not checked, because its board was not read, is open
    again: docs/PRD.md 39.8); the listing's own text and fields win; first seen is never moved, and a known posting is
    never stamped as seen: one the read says nothing new of is not written. A posting a read did not return is left
    as it is, never closed here (the owner, 2026-11-24: "We don't care if a posting is 'seen' until we go to apply.
    No reason to log that or recheck if its active if we aren't applying ot it."): whether it is still up is asked
    when its role goes to apply. A posting is `company`'s unless `company_from_postings` and the posting names its own
    company (a job board lists other employers' roles). Counts what it did in `counts` (seen, new, reopened) and returns
    how many postings the read saw. Each posting a reader gave with the item it
    was read from is kept as a raw copy and a cleansed copy (`raw_copies.keep_items`) when its content changed: a
    posting whose item is other bytes but gives the cleaner exactly what the posting's last copy was made from (an
    applicant count moved, nothing else) keeps neither, and wakes no role (`raw_copies.unchanged`), while the index row
    is brought up to date as always; the cleansed copy is what the gates and the ranker read (`cleansed.py`), and the
    raw row is for the cleaner alone; `reader` says who read it (default: the job system's adapter) and
    `reader_version` the skill's. `group` is `group_board.held` of the employer when its board is a group's: a
    posting is then that employer's only when it names it, another company's when it names that, and the parent's
    (the employer the board carries) when it names none, never stopped (2.54.4, narrowed 2.55.1).

    **One transaction, or slices.** By default the whole read is written in the caller's transaction, as it always was;
    there the loop is given back between postings and between pages of rows, and that is all that changes. The night's
    board read (`refresh`) asks for `sliced`, and so do a site's read by its skill (`site_reads.py`) and a board
    search (the board's guest reader, docs/PRD.md path 48): the postings and raw rows are read with
    nothing locked, what needs no row (the item's hash and bytes, the cleaner's answer: 14 ms a changed posting, most of
    what a board costs) is made with no transaction open, and the board is written `SLICE_SEEN` postings (or
    `SLICE_ROWS` rows) at a time, each slice committed before the next, so
    no row is held for longer than a slice (docs/PRD.md 28.8). The cleaner's answers for a slice are made just before it
    is written and let go once it is, so memory holds a slice's, not the board's. A slice is locked first, in id order,
    and each posting is written as it is then (a detail read or a hand-in may have changed it since the read). A slice
    is a savepoint of its own: one that fails is rolled back alone, the slices before it stay saved, and `counts` say
    what was saved.
    `sliced` must be asked by a caller that holds no row of the board's postings (it commits between slices)."""
    kept = {"source_id": source_id, "ats_name": ats_name, "company": company, "now": now, "counts": counts,
            "company_from_postings": company_from_postings, "reader": reader,
            "reader_version": reader_version, "group": group}
    if sliced:
        return await _store_sliced(session, owner, listing, **kept)
    return await _store_whole(session, owner, listing, **kept)


@dataclass
class _Listed:
    """One posting of a read, as the save writes it: made from the listing alone, with nothing of the database in it."""

    ext_id: str
    title: str
    name: str
    posting: Any  # the reader's posting: the fields, and the item it was read from (`raw`)
    prepared: raw_copies.Prepared | None = None
    #: A group's board (`group_board`): the read says whose the posting is (`name`).
    group: bool = False


def _listed(listing, *, company: str, company_from_postings: bool,
            group: group_board.Held | None = None) -> list[_Listed]:
    """The postings of a read worth keeping, once each, in the order the read gave them."""
    out: list[_Listed] = []
    seen: set[str] = set()
    for raw in listing.postings:
        ext_id = posting_link.ext_form(str(raw.get("ext_id") or "").strip(), raw.get("url"))
        title = str(raw.get("title") or "").strip()
        if not ext_id or not title or ext_id in seen:
            continue
        seen.add(ext_id)
        if group is not None:
            whose = group_board.attribute(group, raw, title)
            out.append(_Listed(ext_id, title, whose.company, raw, group=True))
            continue
        name = (str(raw.get("company") or "").strip()[:200] if company_from_postings else "") or company
        out.append(_Listed(ext_id, title, name, raw))
    return out


async def _named_by_link(session: AsyncSession, owner: str, items: list[_Listed], company_from_postings: bool) -> None:
    """A job site's posting that names no company of its own (the name is the site's host, the link's own) is named by
    the customer its link names (docs/PRD.md 32.3l): the existing employer that link belongs to, else the customer's
    words (`ats.customer_name`: never a job system's own domain word, a generic word or a bare host, so then the
    posting keeps the host as it was). Once for each customer, not for each posting."""
    if not company_from_postings:
        return
    from app.jobsearch.employers import core as employers  # it reads the index, which reads this module

    said: dict[tuple[str, str | None], str | None] = {}
    for item in items:
        link = (item.posting.get("url") if isinstance(item.posting, dict) else getattr(item.posting, "url", None))
        if item.group or not employers.host_named(item.name, [link]):
            continue
        key = (item.name, ats.customer_name(link))
        if key not in said:
            found, words = await employers.of_link_or_name(session, owner, [link])
            said[key] = found.name if found is not None else words
        if name := said[key]:
            item.name = name


def judge_again(posting: JobPosting) -> None:
    """A posting the filter had judged, now open again, is judged again by the one gate check (`gating.sift`), as one
    nobody has filtered. A re-gate does not read what is closed (the owner, 2026-11-18: "Any edit to hard gates
    shouldn't check anything already closed."), so what it holds may be older than the gates; judged now, it is right
    when it returns. A role's posting and one the owner asked to read anyway are not the filter's to judge."""
    if posting.filtered_at is not None and posting.opportunity_id is None and not posting.owner_override:
        posting.filtered_at = posting.filtered_by = posting.route = posting.route_why = None


def _reopened(posting: JobPosting) -> None:
    """A posting its board took down is listed again: it is open, and judged again (`judge_again`)."""
    posting.closed_at = None
    judge_again(posting)


#: What `_wanted` compares a known posting by, besides the listing's own fields (`FIELDS`).
_COMPARED = ("id", "ext_id", "closed_at", "not_checked_at", "title", "match_key", "posted", "links",
             "listed_updated_at", "text_stale_at", "company", "filtered_at", "filtered_by", "stop_gate_id",
             "opportunity_id", "owner_override", *FIELDS)
_MISSING = object()


def _wanted(current: Mapping[str, Any], item: _Listed) -> dict[str, Any]:
    """What the read says of a posting, as the values its row should hold: open (checked), the listing's fields, the
    title and its key, the date, and every link it appeared under. `current` is what the row holds now (the `_COMPARED`
    columns). The listing's text is not one of them: it is in the item the raw layer keeps (`raw_copies.keep_items`),
    and an item that says another text is a new raw row (the owner, 2026-11-25). A known posting is not stamped as seen
    (the owner, 2026-11-24: "We don't care if a posting is 'seen' until we go to apply"): a read that says nothing new
    writes nothing (`_differs`)."""
    raw = item.posting
    out: dict[str, Any] = {"not_checked_at": None}  # the board is read and lists it: it is open (docs/PRD.md 39.8)
    for field in FIELDS:
        if raw.get(field) is not None and not (field == "location" and _keeps_places(current["location"], raw[field])):
            out[field] = posting_link.clean(raw[field]) if field in LINK_FIELDS else raw[field]
    out["title"] = item.title[:500]
    out["match_key"] = match_key(item.name, item.title)
    if item.group:  # a group's board: the company is the one the posting names, else the parent's
        out["company"] = item.name[:200]
    if current["stop_gate_id"] == group_board.LINE:  # the first build's stop is lifted: nothing stops a posting for it
        out.update(group_board.CLEARED)
    read = dates.iso_day(raw.get("posted"))  # posted once: a later read never says a later day (PRD 28.9)
    have = current["posted"]
    out["posted"] = min(read, have) if read and have else read or have
    link = posting_link.clean(raw.get("url"))
    links = current["links"] or []
    if link and link not in links:
        out["links"] = [*links, link]
    if (said := getattr(raw, "updated", None)) is not None:
        # A list that says when the posting changed: a change after the last list's is a text to read again, unless the
        # list carries the text itself, which then fills it (the owner, 2026-11-27: "yes to all4"; 2026-12-08: "yes, A
        # and B"; docs/PRD.md 28.8a).
        out["listed_updated_at"] = said
        if current["listed_updated_at"] is not None and said > current["listed_updated_at"] and not raw.get("text"):
            out["text_stale_at"] = said
    if raw.get("text"):
        out["text_stale_at"] = None  # the list gave the text: it is read, whatever it said before
    return out


def _differs(current: Mapping[str, Any], wanted: Mapping[str, Any]) -> bool:
    """Whether a known posting's row would change if `wanted` were put on it. A closed posting is one (it reopens)."""
    return current["closed_at"] is not None or any(current.get(k, _MISSING) != v for k, v in wanted.items())


def _assign(posting: JobPosting, item: _Listed) -> None:
    """Put what the read says on a posting row (`_wanted`), the fields that differ only."""
    current = {k: getattr(posting, k) for k in _COMPARED}
    for field, value in _wanted(current, item).items():
        if getattr(posting, field) != value:
            setattr(posting, field, value)


def _new_posting(owner: str, source_id: uuid.UUID, ats_name: str, item: _Listed, now: datetime) -> JobPosting:
    return JobPosting(owner=owner, employer_id=source_id, ats=ats_name, ext_id=item.ext_id, company=item.name,
                      first_seen=now, last_seen=now, links=[])


async def _store_whole(session: AsyncSession, owner: str, listing, *, source_id: uuid.UUID, ats_name: str,
                       company: str, now: datetime, counts: dict, company_from_postings: bool,
                       reader: str | None, reader_version: int | None, group: group_board.Held | None = None) -> int:
    """`store`, all of it in the caller's transaction."""
    coop = Cooperate()
    # The rows are read a page at a time, the loop given back between pages.
    known: dict[str, JobPosting] = {}
    after = None
    while True:
        query = select(JobPosting).where(JobPosting.owner == owner, JobPosting.employer_id == source_id).order_by(
            JobPosting.ext_id).limit(PARTITION)
        page = (await session.scalars(query if after is None else query.where(JobPosting.ext_id > after))).all()
        known.update((p.ext_id, p) for p in page)
        if len(page) < PARTITION:
            break
        after = page[-1].ext_id
        await coop()
    seen_ids = set()
    copies: list[tuple[JobPosting, dict, str | None]] = []
    moved: list[JobPosting] = []
    listed = _listed(listing, company=company, company_from_postings=company_from_postings, group=group)
    await _named_by_link(session, owner, listed, company_from_postings)
    for item in listed:
        await coop()
        seen_ids.add(item.ext_id)
        counts["seen"] += 1
        posting = known.get(item.ext_id)
        if posting is None:
            posting = _new_posting(owner, source_id, ats_name, item, now)
            session.add(posting)
            counts["new"] += 1
        elif posting.closed_at is not None:
            _reopened(posting)
            counts["reopened"] += 1
        before = posting.company
        _assign(posting, item)
        if item.group and posting.opportunity_id and posting.company != before:
            moved.append(posting)
        copies.append((posting, item.posting, item.name))
    if moved:
        await session.flush()
        await group_board.move_roles(session, owner, moved)
    if any(getattr(listed, "raw", None) is not None for _, listed, _ in copies):
        await session.flush()  # the index rows are there before the copies that point at them
        await raw_copies.keep_items(session, owner, source_id, copies, reader=reader or f"adapter:{ats_name}",
                                    reader_version=reader_version, now=now)
    return len(seen_ids)


async def _known(session: AsyncSession, owner: str, source_id: uuid.UUID,
                 items: list[_Listed]) -> dict[str, dict[str, Any]]:
    """What the index holds of the postings a read names, by ext_id, as bare values (no row is loaded): the columns
    `_wanted` compares. A posting the read names that is not here is new."""
    known: dict[str, dict[str, Any]] = {}
    named = sorted({i.ext_id for i in items})
    columns = [getattr(JobPosting, c) for c in _COMPARED]
    for at in range(0, len(named), raw_copies.HEADS_AT_ONCE):
        rows = await session.execute(select(*columns).where(
            JobPosting.owner == owner, JobPosting.employer_id == source_id,
            JobPosting.ext_id.in_(named[at:at + raw_copies.HEADS_AT_ONCE])))
        known.update((row.ext_id, dict(row._mapping)) for row in rows.all())
    return known


async def _store_sliced(session: AsyncSession, owner: str, listing, *, source_id: uuid.UUID, ats_name: str,
                        company: str, now: datetime, counts: dict, company_from_postings: bool,
                        reader: str | None, reader_version: int | None, group: group_board.Held | None = None) -> int:
    """`store`, a slice at a time: read with nothing locked, find which items are new or say something new, then for
    each slice prepare it with no transaction open, then write and commit it (`SLICE_SEEN` postings). A known posting
    that the read says nothing new of is not written at all (`_differs`)."""
    items = _listed(listing, company=company, company_from_postings=company_from_postings, group=group)
    await _named_by_link(session, owner, items, company_from_postings)
    seen_ids = {i.ext_id for i in items}
    with_item = [i for i in items if getattr(i.posting, "raw", None) is not None]
    reader = reader or f"adapter:{ats_name}"
    # 1. What the index holds, read with nothing locked and released at once (a savepoint: a read that fails leaves the
    #    session as it was).
    async with off_turn.reading(session) as apart:  # a reader's session where `session` is free: no writer's turn
        known = await _known(apart, owner, source_id, items)
        have = await raw_copies.heads(apart, owner, source_id, [i.ext_id for i in with_item])
    await db.release_if_free(session)
    existing = {ext_id: row["id"] for ext_id, row in known.items()}
    # 2. Which items are new: each item's bytes and hash. Nothing here touches a row; the loop is given back between
    #    postings. The bytes are kept for the items that are new, until the slice that holds them is prepared.
    coop = Cooperate()
    changed: dict[str, tuple[bytes, str, str]] = {}
    with session.no_autoflush:
        for item in with_item:
            await coop()
            body, content_type, sha = raw_copies.item_bytes(item.posting.raw)
            if raw_copies.is_new(have.get(item.ext_id, []), sha):
                changed[item.ext_id] = (body, content_type, sha)
    # A known posting whose row would not change and whose item is not new needs no write and no turn.
    work: list[_Listed] = []
    for item in items:
        await coop()
        row = known.get(item.ext_id)
        if row is None or item.ext_id in changed or _differs(row, _wanted(row, item)):
            work.append(item)
    counts["seen"] += len(items) - len(work)
    # 3. The slices. Each is prepared just before it is written and its answers are let go once it is saved, so what is
    #    held at a time is a slice's, not the board's (a 10,000-posting board's items are four times its listing).
    for chunk in _slices(work, existing, changed):
        await _prepare(session, owner, [i for i in chunk if i.ext_id in changed], changed, have, coop)
        new, reopened = await _write_slice(session, owner, chunk, existing, source_id=source_id, ats_name=ats_name,
                                           now=now, reader=reader, reader_version=reader_version)
        for item in chunk:
            item.prepared = None
            changed.pop(item.ext_id, None)
        counts["seen"] += len(chunk)
        counts["new"] += new
        counts["reopened"] += reopened
        await db.release_if_free(session)
    return len(seen_ids)


async def _prepare(session: AsyncSession, owner: str, chunk: list[_Listed],
                   changed: dict[str, tuple[bytes, str, str]], have: dict[str, list[raw_copies.Held]],
                   coop: Cooperate) -> None:
    """What needs no row, made for the items of a slice before it takes a lock: for each, whether it changes anything
    the cleaner reads (`raw_copies.unchanged`: a posting that holds an item and a current copy and gives the cleaner
    the same inputs is marked, and nothing more is made of it), else the cleaner's answer (14 ms a changed posting, most
    of what a board costs). The only reads are the parse of the rows a posting's copy folds (a page at a time, then let
    go) and which of the postings' newest rows hold a copy of this cleaner version (one statement a page); both are
    released before the cleaner runs, so no transaction is open while it does."""
    for at in range(0, len(chunk), PARTITION):
        batch = chunk[at:at + PARTITION]
        async with off_turn.reading(session) as reader:
            await raw_copies.with_parse(reader, [have.get(item.ext_id, []) for item in batch])
            current = await raw_copies.current_copies(reader, owner, [have.get(item.ext_id, []) for item in batch])
        await db.release_if_free(session)
        with session.no_autoflush:
            for item in batch:
                await coop()
                body, content_type, sha = changed[item.ext_id]
                item.prepared = raw_copies.prepare(item.ext_id, item.posting, item.name, body, content_type, sha,
                                                   have.get(item.ext_id, []), current)
                raw_copies.forget_parse(have.get(item.ext_id, []))


def _slices(items: list[_Listed], existing: dict[str, uuid.UUID], changed: Collection[str]) -> list[list[_Listed]]:
    """The postings of a read cut into slices: at most `SLICE_SEEN` postings and `SLICE_ROWS` rows to write (a new
    posting, and a raw copy and a cleansed copy for each item that is new), in the order the read gave them. An item
    that `_prepare` finds changed nothing the cleaner reads (`raw_copies.unchanged`) is counted here as written and
    writes none, so its slice is smaller than the budget, never larger."""
    out: list[list[_Listed]] = []
    chunk: list[_Listed] = []
    rows = 0
    for item in items:
        cost = (0 if item.ext_id in existing else 1) + (2 if item.ext_id in changed else 0)
        if chunk and (len(chunk) >= SLICE_SEEN or rows + cost > SLICE_ROWS):
            out.append(chunk)
            chunk, rows = [], 0
        chunk.append(item)
        rows += cost
    if chunk:
        out.append(chunk)
    return out


async def _write_slice(session: AsyncSession, owner: str, chunk: list[_Listed], existing: dict[str, uuid.UUID], *,
                       source_id: uuid.UUID, ats_name: str, now: datetime, reader: str,
                       reader_version: int | None) -> tuple[int, int]:
    """Write one slice, in a savepoint of its own: the known postings of it are locked first (`FOR NO KEY UPDATE`, in id
    order) and written as they are now, so what a read of a posting's page or a hand-in changed
    since the board was read is not undone from a stale copy; then the raw and cleansed copies. Returns how many
    postings were new and how many reopened."""
    new = reopened = 0
    async with session.begin_nested():
        ids = [existing[i.ext_id] for i in chunk if i.ext_id in existing]
        rows = (await as_read.lock(session, JobPosting, ids)).rows
        pairs: list[tuple[JobPosting, raw_copies.Prepared]] = []
        moved: list[JobPosting] = []
        for item in chunk:
            posting_id = existing.get(item.ext_id)
            if posting_id is None:
                posting = _new_posting(owner, source_id, ats_name, item, now)
                session.add(posting)
                new += 1
            elif (posting := rows.get(posting_id)) is None:
                continue  # gone since it was read: the next read finds it new
            elif posting.closed_at is not None:
                _reopened(posting)
                reopened += 1
            before = posting.company
            _assign(posting, item)
            if item.group and posting.opportunity_id and posting.company != before:
                moved.append(posting)
            if item.prepared is not None:
                pairs.append((posting, item.prepared))
        await session.flush()  # the index rows are there before the copies that point at them
        if moved:
            await group_board.move_roles(session, owner, moved)
        await raw_copies.keep_prepared(session, owner, source_id, pairs, reader=reader,
                                       reader_version=reader_version, now=now)
    return new, reopened


#: A posting whose description was tried and not read is left alone this many days before it is tried again, so the few
#: that cannot be read do not take the night's reads from the others, every night.
DETAIL_RETRY_DAYS = 3
#: A posting whose plain reads gave no text this many times in a row, each for a reason that means the page holds no
#: posting (`TEXT_LETGO_WHY`), is left out of the owed texts for `TEXT_LETGO_DAYS` (the owner, 2026-12-09: about 34
#: postings, probably removed, were retried every 3 days and held a job system's boards back about 4 hours). A refusal
#: or a timeout keeps the `DETAIL_RETRY_DAYS` retry.
TEXT_LETGO_AFTER = 2
TEXT_LETGO_DAYS = 14
TEXT_LETGO_WHY = frozenset({"no_page_data", "gone"})  # `down` (a 5xx, a closed connection) is never held against a site


def needing_text(owner: str, now: datetime | None = None) -> tuple:
    """The conditions on a posting for its text to be fetched now (docs/PRD.md 39.6): it is open
    (`JobPosting.is_open`), the code gates let it through, it has no text (or under `cleansed.MIN_TEXT` characters: a
    snippet is not a posting), its job system can give it, and it was not tried in the last `DETAIL_RETRY_DAYS` (nor,
    when two reads in a row gave no text for a reason that means the page holds no posting, in the last
    `TEXT_LETGO_DAYS`: `no_text_reads`). A
    posting any filter stopped (a code gate or the title screen) is owed none (the owner, 2026-12-09: only live roles'
    postings are owed a read), unless the owner said "read it anyway" (`owner_override`) to a stop that was not a code
    gate's. A posting a change to the owner's settings lets through (the stop taken off it is all it takes) is in the
    set, whatever night it was first read. The posting of a role (`ats.NO_DETAIL`) and one read in the owner's browser
    have no job system to ask: their text is what a reader or the analyst brought back (39.7), or the page's. A
    posting on an employer's own site that has a link is the exception: its own page is read (`read_page`). A posting
    of a role the app gave up on (`analysis.send_back`: findings graded nothing of the text it was sent back for,
    twice) is not in it: the text the read would bring back would only be the page that was let go. Two more are not
    in it (the owner, 2026-12-08, the bug hunt's findings): a posting of a role that has ended or been gated out
    (`stages.CLOSED`) serves no stage; this is a query, not a mark, so the posting is owed again by this same
    condition the moment its role leaves those stages (a regate, a change of settings, the owner moving it back); and
    a posting of a job system read only in the page browser (its reader's `page_only`) has no plain read to try, so
    the step neither stamps it tried nor counts it owed: its text is the browser queue's (28.5c)."""
    now = now or datetime.now(UTC)
    ended = aliased(Opportunity)
    page_only = page_only_systems()
    return (
        JobPosting.owner == owner, JobPosting.is_open, JobPosting.filtered_at.is_not(None),
        ~posting_of_a_role_given_up(),
        ~exists().where(ended.id == JobPosting.opportunity_id, ended.status.in_(stages.CLOSED)),
        *([JobPosting.ats.not_in(page_only)] if page_only else []),
        or_(JobPosting.filtered_by.is_(None),  # any filter stop owes none, bar read-anyway
            and_(JobPosting.owner_override.is_(True), JobPosting.judged_by != judged.GATE)),
        or_(JobPosting.text_stale_at.is_not(None),  # the list said it changed since its text was read: read again
            and_(whole.posting_thin_sql(),  # none, or a snippet, and not tried lately
                 or_(JobPosting.detail_at.is_(None), JobPosting.detail_at < now - timedelta(days=DETAIL_RETRY_DAYS)))),
        or_(JobPosting.no_text_reads.is_(None), JobPosting.no_text_reads < TEXT_LETGO_AFTER,  # let go for a while
            JobPosting.detail_at.is_(None), JobPosting.detail_at < now - timedelta(days=TEXT_LETGO_DAYS)),
        or_(JobPosting.ats.not_in(ats.NO_DETAIL),
            and_(JobPosting.ats == ats.OWN_SITE, JobPosting.url.is_not(None), JobPosting.url != "")),
    )


def page_only_systems() -> list[str]:
    """The job systems (`ats`) whose reader is read only in the page browser (its `page_only`): no plain request is
    made to them, so the plain text step has nothing to try for their postings."""
    return sorted(name for name, adapter in adapters.ADAPTERS.items() if getattr(adapter, "page_only", False))


def never_read_first() -> tuple:
    """The leading order keys of the text step (the owner, 2026-12-08: "yes"): a posting with no usable text (none, or a
    snippet) before a re-read of one that holds text, marked stale because its list said it changed. Within each, the
    caller's own likeliest-first order follows."""
    return (case((whole.posting_thin_sql(), 0), else_=1),)


def details_where(owner: str) -> tuple:
    """What `fill_role_details` takes, for a query that joins each posting to its role (`Opportunity.id ==
    JobPosting.opportunity_id`): the postings that need text (`needing_text`, which leaves out a role the app gave up
    on) of roles before Ready to Launch."""
    return (*needing_text(owner), Opportunity.status.in_(stages.PRE_READY))


async def _employers_of(session: AsyncSession, rows: list[JobPosting]) -> dict[uuid.UUID, Employer]:
    return {e.id: e for e in (await session.scalars(select(Employer).where(
        Employer.id.in_({p.employer_id for p in rows} or {None})))).all()}


async def _detail_recipes(session: AsyncSession, rows: list[JobPosting]) -> dict[uuid.UUID, Any]:
    """The live recipe of each employer's site, by employer id, for the employers of these own-site postings whose
    recipe has a detail request (`skills.RequestRecipe.detail`): the postings it listed are read by it, as the night's
    read does (`recipe_live.with_details`), with no browser."""
    wanted = {p.employer_id for p in rows if p.ats == ats.OWN_SITE and p.employer_id is not None}
    if not wanted:
        return {}
    from app.sites import skills  # the sites read the job systems, which read this module
    from app.sites.models import Site, SiteRecipe

    found = (await session.execute(
        select(Site.employer_id, SiteRecipe.recipe).join(SiteRecipe, SiteRecipe.site_id == Site.id)
        .where(Site.employer_id.in_(wanted), SiteRecipe.retired_at.is_(None), SiteRecipe.state == "live")
        .order_by(SiteRecipe.version))).all()
    out: dict[uuid.UUID, Any] = {}
    for employer_id, raw in found:
        if employer_id is None:
            continue
        try:
            recipe = skills.parse_recipe(raw)
        except Exception:  # a recipe that no longer parses reads nothing
            continue
        if isinstance(recipe, skills.RequestRecipe) and recipe.detail is not None:
            out[employer_id] = recipe
    return out


async def _read_by_recipe(fetch: Fetcher, recipe: Any, posting: JobPosting) -> dict | None:
    """One posting's description by its site's recipe (`skills.read_detail`); None for a refusal, a block, an answer
    that is not what the recipe reads, or a posting the answer says is gone: nothing is kept (marked tried)."""
    from app.sites import skills

    try:
        got = await skills.read_detail(fetch, recipe, posting.ext_id)
    except Exception:  # one posting's failure, a block among them, is a stop for that posting alone
        return None
    return {"text": got.text} if got.text else None


class Reading(NamedTuple):
    """What one read of one posting said: its text (whole, as the source gave it; None when it gave none), the facts it
    stated besides (work mode, place, posted day), when the source said the posting no longer exists (404 or 410,
    `polite.gone`, or the job system's own list of open postings not holding it), the words for the role's history, and,
    when a page read for a role stated the title of another job
    (`this_posting.same_job`), that title: a page that is another job's gives no text and none of its
    facts. `refused` is what robots.txt said when it asks not to read the route the job system's reader reads the
    posting at (`polite.RobotsRefused`): the reader's own
    route was refused, which says nothing of the posting, so the next reader is to try it. `no_feed`: the link is on no
    job system whose feed answers for one posting (`outcome` says so)."""

    text: str | None
    facts: dict
    gone: str | None
    other: str | None = None
    refused: str | None = None
    stopped: str | None = None  # the host refused or rests (`polite.Refused`): no reader goes round it
    no_feed: bool = False
    answered: bool = False  # the page answered 200 as a page and held no posting text (`read_page`)

    @property
    def outcome(self) -> str:
        """What the read came to, for the one who must choose what to do next without guessing from a None: `TEXT` (a
        whole text), `CLOSED` (the system says the posting is gone), `UNAVAILABLE` (its host refused or rests, or its
        route is robots.txt's), `NO_FEED` (the link has no feed to ask) or `SILENT` (the feed answered with no text)."""
        if self.text:
            return TEXT
        if self.gone:
            return CLOSED
        if self.stopped or self.refused:
            return UNAVAILABLE
        return NO_FEED if self.no_feed else SILENT


#: What `Reading.outcome` says.
TEXT, CLOSED, UNAVAILABLE, NO_FEED, SILENT = "text", "closed", "unavailable", "no_feed", "silent"
#: What a read that reached nothing says: no text, no facts, nothing about the posting being gone.
NOTHING = Reading(None, {}, None)
#: What a read of a link on no job system with a feed says.
NO_FEED_AT_ALL = Reading(None, {}, None, no_feed=True)
#: The facts a read keeps besides a text.
READ_FACTS = ("work_mode", "location", "posted")


def _said(got: dict) -> Reading:
    said = {k: (got.get(k) or "").strip() for k in ("text", *READ_FACTS)}
    said = {k: v for k, v in said.items() if v}
    return Reading(said.pop("text", None), said, None)


async def read_link(fetch: Fetcher, link: str, employer: ats.Board | None = None) -> Reading:
    """What the job system says of the posting a link opens, from the system's own answer for that posting, for every
    system whose reader can read one alone (`ats.parse(link, employer).read`): the text as the system gave it, stripped,
    and the work mode (remote, hybrid, onsite), place and posted day when the answer gives them. The posting's page is
    never asked. A system read from a runbook (a feed) is asked in this order: its own answer for the posting
    (`detail`), then, when that gave no text, its board's list on the same feed, the posting picked out of it by its
    id. `gone` says so when the system answers 404 or 410 for the posting and its list does not hold it, or answers the
    list without it (a list read to its end, never a cut one). Nothing when the link is on no such system (`no_feed`)
    or the read is blocked or fails; never raises for a refusal, an HTTP error or an answer that is not what the reader
    reads."""
    at = ats.parse(link, employer) if employer is not None else ats.parse(link)
    if at is None or at.read is None:
        return NO_FEED_AT_ALL
    reader = at.read.reader
    if getattr(reader, "page_only", False):  # read only in the page browser: no plain request, so no word from here
        return NOTHING
    if not isinstance(reader, FeedAdapter):  # a reader that is code: its own answer, as it always was
        return await _detail_only(fetch, link, at)
    gone = refused = None
    if reader.feed.detail is not None and not reader.detail_is_item:
        try:
            with polite.posting_page():  # a bare 403 on the posting's own call is a removed posting, not a refusal
                got = await reader.detail(fetch, at.read.board.parts, at.read.posting)
        except adapters.AdapterError as exc:
            gone = polite.posting_gone(link, exc.status)
            if str(exc) == feed_read.NO_ADDRESS:  # no word from the feed: its address could not be built for the board
                log.info("feed read of %s: the board's parts do not make the feed's address", urlsplit(link).hostname)
        except RobotsRefused as exc:
            refused = str(exc)
        except Refused as exc:
            return Reading(None, {}, None, None, None, str(exc) or type(exc).__name__)
        except (httpx.HTTPError, ValueError):
            pass
        else:
            if (said := _said(got)).text:
                return said
    page_read = reader.feed.detail is not None and reader.feed.detail.answer != "json"
    if page_read or reader.runbook.flags.posting_only:  # its feed is the posting's own page, or its list is not read
        return Reading(None, {}, gone, None, refused)
    try:
        board = await reader.read(fetch, at.read.board.parts)
    except adapters.AdapterError:
        return Reading(None, {}, gone, None, refused)
    except RobotsRefused as exc:
        return Reading(None, {}, gone, None, str(exc))
    except Refused as exc:
        return Reading(None, {}, gone, None, None, str(exc) or type(exc).__name__)
    except (httpx.HTTPError, ValueError):
        return Reading(None, {}, gone, None, refused)
    ext_id = str(at.read.posting["ext_id"])
    listed = next((p for p in board.postings if str(p.get("ext_id")) == ext_id), None)
    if listed is not None:
        return _said(listed)
    if board.postings and not board.truncated:  # the feed answered with its whole board, and the posting is not on it
        return Reading(None, {}, gone or f"the job system's own list of open postings does not hold posting {ext_id}.")
    return Reading(None, {}, gone, None, refused)


async def _detail_only(fetch: Fetcher, link: str, at: ats.Link) -> Reading:
    """What a reader that is code says of one posting: its own answer (`detail`), nothing else."""
    assert at.read is not None
    try:
        with polite.posting_page():
            got = await at.read.reader.detail(fetch, at.read.board.parts, at.read.posting)
    except adapters.AdapterError as exc:
        return Reading(None, {}, polite.posting_gone(link, exc.status))
    except RobotsRefused as exc:
        return Reading(None, {}, None, None, str(exc))
    except Refused as exc:
        return Reading(None, {}, None, None, None, str(exc) or type(exc).__name__)
    except (httpx.HTTPError, ValueError):
        return NOTHING
    return _said(got)


async def read_page(fetch: Fetcher, link: str, title: str | None = None) -> Reading:
    """What the page at a link says of the posting, read as a browser shows it to anyone, in one request: the text is
    the JobPosting the page embeds, else the page's own text, and only when it is the whole posting (`whole.why_not`: a
    fragment, a cut-off page or a wall is no text at all); the facts are everything the page states of the job
    (`adapters.page_facts`: title, employer, place, pay, work mode, posted day). With the `title` of the role the page
    is read for, a text is kept only when the page names the role (`this_posting.names_the_role`: its text carries the
    title's words together, or the JobPosting it embeds or a heading has the title): the page of another
    job, or an employer's careers page around a posting that is drawn in the browser, gives no text and none of its
    facts, which are no more the role's than its text; when its embedded JobPosting is another job's, the title it
    states is `Reading.other`, which a link offered as the role's source is refused for (`sourced.accept_source`). A
    page that is not a web page, or a status that is not 200,
    gives nothing; a 404 or 410 is the page saying the posting is gone (`gone`), a block or a 5xx is never that. Polite
    like every read (robots.txt, a request a second to a host); it never raises for a refusal, which is a stop."""
    try:
        reply = await fetch.get(link, posting=True)
    except (Refused, httpx.HTTPError, ValueError):
        return NOTHING
    if reply.status_code != 200 or "html" not in reply.headers.get("content-type", "html").lower():
        return Reading(None, {}, polite.posting_gone(link, reply.status_code, reply.text, reply.headers))
    text = (adapters.page_text(reply.text) or "").strip()
    facts = adapters.page_facts(reply.text)
    kept = text if whole.why_not(text) is None else None
    if kept and title and not this_posting.names_the_role(title, kept, reply.text, facts.get("title")):
        return Reading(None, {}, None, _another_job(title, facts))
    return Reading(kept, facts, None, None if kept else _another_job(title, facts), answered=True)


def _another_job(title: str | None, facts: dict) -> str | None:
    """The title of another job a page states (its embedded JobPosting's), read for the role titled `title`, or None."""
    said = facts.get("title")
    return said if title and said and not this_posting.same_job(title, said) else None


async def read_detail(fetch: Fetcher, employer: Employer | None, posting: JobPosting,
                      gone: list[str] | None = None, why: dict[uuid.UUID, str] | None = None) -> dict | None:
    """What the posting's own page gives (its job system's `detail`), or None when there is no way to read it or the
    read failed: the posting is then left as it was. The page is given the stored posting, place included, so a system
    can tell a place its list left out from one it gave. A job system that answers 404 or 410 for the posting says it is
    gone: when `gone` is given, the words are added to it. When `why` is given, a read that failed says in it, by the
    posting's id, the one word the night log carries: `gone`, `refused`, `timeout`, `down` (a 5xx or a connection that
    failed: the site is down, never held against it) or `no_page_data`."""
    adapter = adapters.ADAPTERS.get(posting.ats)
    if employer is None or adapter is None or getattr(adapter, "page_only", False):  # (page only: no plain request)
        return None
    try:
        with tapping() as replies, polite.posting_page():  # the answers it was made from, for the raw copy
            found = await adapter.detail(fetch, employer.board or {}, {
                "ext_id": posting.ext_id, "url": posting.url, "title": posting.title, "location": posting.location})
        more = found if isinstance(found, adapters.Detailed) else adapters.Detailed(found)
        more.replies = tuple(replies)
        return more
    except adapters.AdapterError as exc:
        said = polite.posting_gone(posting.url or posting.ext_id, exc.status)
        if gone is not None and said:
            gone.append(said)
        if why is not None:
            why[posting.id] = ("gone" if said else "refused" if exc.status in (401, 403, 429)
                               else "down" if exc.status is not None and exc.status >= 500 else "no_page_data")
        return None
    except (Refused, httpx.HTTPError, ValueError) as exc:
        if why is not None:
            why[posting.id] = ("timeout" if isinstance(exc, httpx.TimeoutException)
                               else "refused" if isinstance(exc, Refused)
                               else "no_page_data" if isinstance(exc, ValueError) else "down")  # a closed connection
        return None
    except Exception:  # one posting's unforeseen failure does not stop the others' pages
        log.warning("reading the description of %s (%s) failed unexpectedly", posting.title, posting.ext_id,
                    exc_info=True)
        return None


async def keep_detail(session: AsyncSession, posting: JobPosting, more: dict, now: datetime | None = None) -> bool:
    """Put what the page gave on the posting (the fields the index keeps as they last read, the description and the
    true date) and keep the raw copy of the answer with the cleansed copy that follows, so the copy holds the text as
    soon as the posting does. An answer that came with replies keeps them (`hold.answer`); one that came with
    none and carries a text (a site recipe's detail, an employer's own page, which the app read as plain data) keeps the
    text as a `code:text` row. True when it gave the description."""
    got = bool(more.get("text"))
    posting.posted = dates.iso_day(more.get("posted")) or posting.posted
    for field in FIELDS:
        if more.get(field) is not None:
            setattr(posting, field, more[field])
    now = now or datetime.now(UTC)
    # the raw row and the copy hold the answer's own text (the callers dated the read)
    put = hold.Put(more["text"], hold.KEEP) if got else None
    if getattr(more, "replies", None) or getattr(more, "raw", None) is not None:
        await hold.hold(session, posting, hold.answer(more), put=put, now=now)
    elif got:
        await hold.hold(session, posting, hold.plain("code:text"), put=put, now=now)
    return got


async def fill_details(session: AsyncSession, fetch: Fetcher, postings: list[JobPosting],
                       now: datetime | None = None) -> int:
    """Read the description and true date for postings whose list entry lacked them (a job system's list that gives
    neither). Returns how many were filled. Up to `READ_AT_ONCE` pages are read at once and the fetcher keeps each host
    to one request at a time at its pace (one request a second to it) and each job system to `polite.PLATFORM_AT_ONCE` a
    pace, so a site is no more pressed than reading them one by one, and many employers' postings take about the time of
    the slowest host's.
    A posting whose detail can't be read (a refusal, a bot check, an error) is left as it was, marked as tried
    (`detail_at`) so the night's list passes it over for `DETAIL_RETRY_DAYS`. A posting no read was begun for (no reader
    for its system or employer, or the time ran out first) is not marked: nothing was tried, so
    nothing waits for a retry. The pages are read with no transaction open (`db.release_if_free`: what the caller did
    so far is saved first) and what they gave is kept in a fresh one; `fill_role_details` holds none at all."""
    return (await fill_details_told(session, fetch, postings, now)).filled


@dataclass
class DetailsTold:
    """What `fill_details_told` did, for the night log: how many were `filled`, and by which reader the pages that gave
    text were read (`by_reader`), and why the postings it tried and did not fill were not (`unfilled`:
    `timeup` the read's time was out, `no_reader` nothing reads that posting's page, `no_text` a page read gave
    none)."""

    filled: int = 0
    by_reader: Counter = dc_field(default_factory=Counter)
    unfilled: Counter = dc_field(default_factory=Counter)
    #: The same unfilled postings by job system and one word, `<system>:<reason>` (`gone`, `refused`, `timeout`,
    #: `down`, `no_page_data`; `no_reader` and `timeup` as `unfilled` has them), for the night log's `why` field.
    why: Counter = dc_field(default_factory=Counter)


def reader_of(posting: JobPosting, plan: "DetailPlan") -> str:
    """Who reads this posting's description: its site's live recipe, its employer's own page, or its job system."""
    if posting.ats == ats.OWN_SITE:
        return "recipe" if plan.recipes.get(posting.employer_id) is not None else "own_page"
    return posting.ats or "unknown"


def told_of(plan: "DetailPlan", pages: list[object], fetch: Fetcher) -> DetailsTold:
    """The reader and the reason of each planned posting, from the pages read for them (`pages` in `plan.todo`'s order).
    A count of what was tried, not of what was kept: `filled` is what `keep_details` says."""
    told = DetailsTold()
    for posting, page in zip(plan.todo, pages, strict=False):
        system = posting.ats or "unknown"
        if page is NOT_BEGUN:
            reason = "timeup" if timeup(fetch) else "no_reader"
            told.unfilled[reason] += 1
            told.why[f"{system}:{'timeout' if reason == 'timeup' else 'no_page_data'}"] += 1
        elif isinstance(page, dict) and page.get("text"):
            told.by_reader[reader_of(posting, plan)] += 1
        else:
            told.unfilled["no_text"] += 1
            told.why[f"{system}:{getattr(plan, 'why', {}).get(getattr(posting, 'id', None), 'no_page_data')}"] += 1
    return told


async def fill_details_told(session: AsyncSession, fetch: Fetcher, postings: list[JobPosting],
                            now: datetime | None = None, *, turn: asyncio.Lock | None = None) -> DetailsTold:
    """`fill_details`, with the readers and reasons the night log's `texts.end` line carries. With `turn`, several
    calls share one session (one per read group, side by side): each holds the lock for its database work only, and
    its pages are read with the lock free, so a group waiting out a pace holds no other (docs/PRD.md 28.17)."""
    now = now or datetime.now(UTC)
    async with turn or contextlib.nullcontext():
        plan = await plan_details(session, postings)
        if plan.todo:
            await db.release_if_free(session)
    pages = await read_details(fetch, plan)
    told = told_of(plan, pages, fetch)
    async with turn or contextlib.nullcontext():
        told.filled = await keep_details(session, plan.todo, pages, now, plan.why)
    return told


@dataclass
class DetailPlan:
    """What reading the details of some postings needs, read from the database first: the postings that lack text, and
    their employers and live site recipes. The read itself (`read_details`) touches no session."""

    todo: list[JobPosting]
    employers: dict[uuid.UUID, Employer]
    recipes: dict[uuid.UUID, Any]
    #: Why a posting's read gave nothing, by posting id (`read_detail`'s `why`), filled by `read_details`.
    why: dict[uuid.UUID, str] = dc_field(default_factory=dict)


async def plan_details(session: AsyncSession, postings: list[JobPosting]) -> DetailPlan:
    await role_postings.stash_copies(session, postings)  # a posting with a whole copy and no column text needs none
    todo = [p for p in postings if p.text_stale_at is not None or whole.thin(role_postings.working_of(p))]
    return DetailPlan(todo, await _employers_of(session, todo), await _detail_recipes(session, todo))


async def read_details(fetch: Fetcher, plan: DetailPlan) -> list[object]:
    """Each planned posting's page (or `NOT_BEGUN`), in `plan.todo`'s order, with no database work. The page of a
    posting on an employer's own site gives its text only when it names the posting (`read_page` with its title): the
    text goes on to the posting's role (`posting_text._plan`), so it must be the posting's own page."""
    gate = asyncio.Semaphore(READ_AT_ONCE)

    async def read(posting: JobPosting) -> object:
        token = polite.NOTHING_NEW_AFTER_END.set(True)
        try:
            page = await read_one(posting)
        finally:
            polite.NOTHING_NEW_AFTER_END.reset(token)
        # A request that was to begin after the block's end is turned away by the fetcher (`TurnLate`: nothing was
        # asked) and comes back empty: it is not begun, not a page that had no text, so the run says the text is left
        # for the day's next block (the owner, 2026-11-28; PRD 28.17).
        return NOT_BEGUN if page is None and timeup(fetch) else page

    async def read_one(posting: JobPosting) -> object:
        employer = plan.employers.get(posting.employer_id)
        recipe = plan.recipes.get(posting.employer_id) if posting.ats == ats.OWN_SITE else None
        if recipe is not None:  # the site's live recipe gives details: its request, not the page
            async with gate:
                if timeup(fetch):
                    return NOT_BEGUN
                return await _read_by_recipe(fetch, recipe, posting)
        own_page = posting.ats == ats.OWN_SITE and bool(posting.url)
        if not own_page and (employer is None or adapters.ADAPTERS.get(posting.ats) is None):
            return NOT_BEGUN
        if not own_page and getattr(adapters.ADAPTERS.get(posting.ats), "page_only", False):
            return NOT_BEGUN  # read only in the page browser: no request is made here, so nothing was tried
        async with gate:
            if timeup(fetch):
                return NOT_BEGUN
            if not own_page:
                return await read_detail(fetch, employer, posting, why=plan.why)
            # an employer's own page, as anyone reads it: its text is the posting's only when it names the posting
            reading = await read_page(fetch, (posting.url or "").strip(), posting.title or None)
            if reading.gone and not reading.text:  # the page said the posting no longer exists: the one cause told
                plan.why[posting.id] = "gone"
            elif reading.answered and not reading.text:  # answered, no posting (a refusal or a down page did not)
                plan.why[posting.id] = "no_page_data"
            return {"text": reading.text, **{k: reading.facts[k] for k in READ_FACTS if reading.facts.get(k)}
                    } if reading.text else None

    return await read_by_site(fetch, plan.todo, read)


def read_group_of(posting: JobPosting) -> str:
    """The read group of a posting's page (`_read_group`), for a caller that reads the groups side by side."""
    return _read_group(posting)


def _read_group(posting: JobPosting) -> str:
    """The read group of a posting's page: its job system's, else its own host's (`fetch/groups.py`)."""
    host = urlsplit(posting.url or "").hostname if posting.ats == ats.OWN_SITE else None
    return groups.group_of(posting.ats, host)


async def gather_or_cancel(*aws: Awaitable[Any]) -> list[Any]:
    """`asyncio.gather`, except that when one raises (or the caller is cancelled) every other task is cancelled and
    awaited before this returns, so none is left running past the caller's cleanup (closing the fetcher, the night
    log's end line). The first error surfaces as it does from `gather`."""
    tasks = [asyncio.ensure_future(a) for a in aws]
    try:
        return list(await asyncio.gather(*tasks))
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


async def read_by_site(fetch: Fetcher, rows: list[JobPosting], read: Callable[[JobPosting], Awaitable[object]]
                       ) -> list[object]:
    """What `read` gives for each posting of `rows`, in `rows`' order, one site of a job system at a time (the owner,
    2026-11-24: "Do one after the next."): the postings of one site are read together, under the group's lease
    (`groups.site_turn`), and the next site of the group begins when they are all read, in the night's own order of
    sites (`groups.sites_in_order`: new each night). Groups run side by side. A site whose turn did not come before the
    read's time ran out is `NOT_BEGUN`, as a page the clock stopped at the gate."""
    out: list[object] = [NOT_BEGUN] * len(rows)
    by_group: dict[str, dict[str, list[int]]] = {}
    for at, posting in enumerate(rows):
        by_group.setdefault(_read_group(posting), {}).setdefault(str(posting.employer_id), []).append(at)

    async def one_group(group: str, sites: dict[str, list[int]]) -> None:
        for site in groups.sites_in_order(None, group, sites):
            places = sites[site]
            try:
                async with groups.site_turn(group, site, groups.BATCH, deadline=getattr(fetch, "deadline", None)):
                    got = await gather_or_cancel(*(read(rows[at]) for at in places))
            except groups.TurnTimeUp:
                continue
            for at, page in zip(places, got, strict=True):
                out[at] = page

    await gather_or_cancel(*(one_group(g, sites) for g, sites in by_group.items()))
    return out


async def _lock_to_write(session: AsyncSession, written: list[JobPosting]) -> None:
    """Lock these postings (`FOR NO KEY UPDATE`, in id order, waiting for a row another transaction holds) before the
    first is written, until the caller's transaction ends. A posting's text is written one posting at a time (each
    keeps its raw copy, whose query sends the posting's `UPDATE` before it), and the writers (`keep_details`, for the
    night's descriptions and the pool's, and `read_places`, for the filter) list the postings in orders of their own:
    two over the same postings held one each and asked for the other's ("deadlock detected" on `UPDATE js_postings SET
    text, detail_at`). Taken here in one order, the second waits for the first. `as_read.lock` with `wait`: the caller
    holds no other posting by now (its pages were read with no transaction open, `db.release_if_free`, or its
    transaction is new). `no_key`: the lock the `UPDATE` of the text would take itself, so the two writers still wait
    for each other, and a row that names a posting (a browser item handed out, a raw copy kept) is not held up for the
    writer's whole transaction, as it would be by `FOR UPDATE`."""
    await as_read.lock(session, JobPosting, written, refresh=False)


async def keep_details(session: AsyncSession, postings: list[JobPosting], pages: list[object],
                       now: datetime, why: dict[uuid.UUID, str] | None = None) -> int:
    """Keep what each page gave on its posting (`postings` and `pages` in step). Returns how many were filled. The
    postings it writes are locked first, in id order (`_lock_to_write`). `why` says why a read gave nothing, by posting
    id (`DetailPlan.why`), for the count that lets a posting go (`_count_no_text`)."""
    filled = 0
    tried: set[str] = set()
    pairs = list(zip(postings, pages, strict=True))
    for start in range(0, len(pairs), DETAILS_WRITE_BATCH):
        if start:  # the turn is let go between groups: a second writer waits for one group, not for all
            await db.release_if_free(session)
        filled += await _write_group(session, pairs[start:start + DETAILS_WRITE_BATCH], now, tried, why or {})
    _retry_when_due(session, tried)
    return filled


def _count_no_text(posting: JobPosting, got: bool, why: str | None, now: datetime, thin: bool = True) -> None:
    """Keep the count of reads in a row that gave no text because the page holds no posting: one more for such a read,
    cleared by a read that gave text or failed for another reason (a refusal, a timeout, a site that is down). At
    `TEXT_LETGO_AFTER` the posting's note says it gave no text twice and when it is tried next (`needing_text` leaves it
    out until then). Only a posting that holds no usable text (`thin`) is counted: a failed re-read of one that has
    its text (the list said it changed) leaves it as it was, and it is never let go or noted."""
    if not got and not thin:
        return
    if got or why not in TEXT_LETGO_WHY:  # no word of why counts for none
        posting.no_text_reads = posting.no_text_note = None
        return
    posting.no_text_reads = reads = (posting.no_text_reads or 0) + 1
    if reads >= TEXT_LETGO_AFTER:
        when = (now + timedelta(days=TEXT_LETGO_DAYS)).date().isoformat()
        posting.no_text_note = f"Its posting gave no text twice; it is tried again on {when}."


async def _show_no_text_note(session: AsyncSession, posting: JobPosting, before: str | None) -> None:
    """Put the posting's let-go note on its role's card (`Opportunity.browser_note`), where it stays in Followup needed,
    and take it off again when the count is cleared; another note on the card is left as it is."""
    now_note = posting.no_text_note
    if now_note == before or not posting.opportunity_id:
        return
    role = await session.get(Opportunity, posting.opportunity_id)
    if role is None:
        return
    if now_note:
        if not role.browser_note:
            role.browser_note = now_note
    elif role.browser_note == before:
        role.browser_note = None


async def _write_group(session: AsyncSession, pairs: list[tuple[JobPosting, object]], now: datetime,
                       tried: set[str], why: dict[uuid.UUID, str]) -> int:
    """Write what the pages of one group of postings gave, on the postings already in hand: they are locked first
    (`_lock_to_write`), written in order and flushed. The owners of those it wrote are added to `tried`. Returns how
    many were filled."""
    filled = 0
    await _lock_to_write(session, [p for p, more in pairs if more is not NOT_BEGUN])
    await role_postings.stash_copies(session, [p for p, more in pairs if more is not NOT_BEGUN])
    for posting, more in pairs:
        if more is NOT_BEGUN:
            continue
        thin = whole.thin(role_postings.working_of(posting))  # as it was before this read
        posting.detail_at = now
        posting.text_stale_at = None  # read again, whatever it gave: the next change of the list says so again
        tried.add(posting.owner)
        got = False
        before = posting.no_text_note
        if isinstance(more, dict):
            got = await keep_detail(session, posting, more, now)  # a text put on a posting clears its let-go (`hold`)
            filled += got
        _count_no_text(posting, got, why.get(posting.id), now, thin)
        await _show_no_text_note(session, posting, before)
    await session.flush()
    return filled


def _retry_when_due(session: AsyncSession, owners: set[str]) -> None:
    """A posting whose text was tried (`detail_at`) is left alone for `DETAIL_RETRY_DAYS`; no write happens when that
    time is up, so a to-do is posted for it now, held back until then. Its own
    key, so it is not mistaken for the to-do the hook posts at once for the same write."""
    for owner in owners:
        queue.post(session, owner, queue.ROLE_DETAILS, ["retry"], after=timedelta(days=DETAIL_RETRY_DAYS),
                   cause="core:details.retry")


@dataclass(frozen=True)
class DetailsRead:
    """What one read of the descriptions roles lack did: how many postings were `filled` with text, and how many were
    `settled`: every posting the read left no longer owed, the ones a read was begun for (marked tried, whatever the
    page gave) and the ones that got their text meanwhile. A posting no read was begun for (no reader for its system, or
    the time ran out) is neither: it is still owed, and a look that settled nothing has nothing to repeat."""

    filled: int = 0
    settled: int = 0


async def fill_role_details(owner: str, fetch: Fetcher, limit: int, now: datetime | None = None) -> int:
    """`read_role_details`, as the count of postings it filled (what the pipeline's turn and the pull ask)."""
    return (await read_role_details(owner, fetch, limit, now)).filled


async def read_role_details(owner: str, fetch: Fetcher, limit: int, now: datetime | None = None) -> DetailsRead:
    """Read the description of up to `limit` postings of roles still in play that have none (or a snippet: under
    `cleansed.MIN_TEXT`), by code from their job system, the newest first. A role waits in Cleansed Data, unranked,
    until this gives it text; the raw and cleansed copies the read keeps are what it is ranked on. Returns how many were
    filled, and how many left the owed set (`DetailsRead`). Code only, so it runs at any hour (`pool.queue_details`).

    Its own transactions (`db.read_fetch_write`): the postings are chosen in one, the pages are read with none open
    (a turn's reads took up to 40 seconds inside one, holding its connection), and what they gave is kept in another,
    on the postings as they are then (one that got its text meanwhile is left as it is)."""
    now =now or datetime.now(UTC)
    newest = func.coalesce(JobPosting.posted, func.date(JobPosting.first_seen))

    async def choose(session: AsyncSession) -> DetailPlan:
        rows = list((await session.scalars(
            select(JobPosting).join(Opportunity, Opportunity.id == JobPosting.opportunity_id)
            .where(*details_where(owner))
            .order_by(newest.desc(), JobPosting.first_seen.desc(), JobPosting.id).limit(limit))).all())
        return await plan_details(session, rows)

    async def read(plan: DetailPlan) -> tuple[DetailPlan, list[object]]:
        return plan, (await read_details(fetch, plan) if plan.todo else [])

    async def keep(session: AsyncSession, read_out: tuple[DetailPlan, list[object]]) -> DetailsRead:
        plan, pages = read_out
        filled, still_owed = 0, 0
        for start in range(0, len(plan.todo), DETAILS_WRITE_BATCH):
            if start:  # the turn is let go between batches: a second writer waits for one batch, not for all
                await db.release(session)
            batch = list(zip(plan.todo, pages, strict=True))[start:start + DETAILS_WRITE_BATCH]
            now_rows = {p.id: p for p in (await session.scalars(select(JobPosting).where(
                JobPosting.id.in_([p.id for p, _ in batch] or [None])))).all()}  # looked at again, batch by batch
            await role_postings.stash_copies(session, now_rows.values())  # the text a posting holds is its copy's
            pairs = [(now_rows[p.id], page) for p, page in batch
                     if p.id in now_rows and (now_rows[p.id].text_stale_at is not None
                                              or whole.thin(role_postings.working_of(now_rows[p.id])))]
            filled += await keep_details(session, [p for p, _ in pairs], [page for _, page in pairs], now, plan.why)
            still_owed += sum(1 for _, page in pairs if page is NOT_BEGUN)
        return DetailsRead(filled, len(plan.todo) - still_owed)

    return await db.read_fetch_write(choose, read, keep)


def wants_places(posting: JobPosting) -> bool:
    """Whether the posting's place is unknown (its list gave none, or only a count of places: `says_no_place`) and its
    job system's own page names the places (`Adapter.places`), so reading that page can settle it."""
    return bool(getattr(adapters.ADAPTERS.get(posting.ats), "places", False)) and says_no_place(posting.location)


async def read_places(session: AsyncSession, fetch: Fetcher, rows: list[JobPosting],
                      now: datetime | None = None) -> None:
    """Read the own page of each of these postings (those for which `wants_places`) to learn where the work is, and keep
    what the page gives: the places and, in the same answer, the description and the true date (so the night's
    descriptions need not read it again). A posting whose page can't be read is left as it was, marked as tried like a
    description (`detail_at`), and its place stays unknown. Up to `READ_AT_ONCE` pages are read at once; the fetcher
    keeps each host to one request at a time at its pace (one request a second to it) and each job system to
    `polite.PLATFORM_AT_ONCE` a pace, so a site is no more pressed than by reading them one by one. Once the
    night's time has run out (`polite.timeup`, docs/PRD.md 28.17) no page is begun: a posting not read is left as it
    was, not marked as tried, and its place stays unknown. The postings it writes are locked first, in id order
    (`_lock_to_write`)."""
    now = now or datetime.now(UTC)
    employers = await _employers_of(session, rows)
    gate = asyncio.Semaphore(READ_AT_ONCE)

    async def read(posting: JobPosting) -> object:
        async with gate:
            if timeup(fetch):  # the night's read ran out of time before this page was begun
                return NOT_BEGUN
            return await read_detail(fetch, employers.get(posting.employer_id), posting, why=why)

    why: dict[uuid.UUID, str] = {}
    if rows:
        await db.release_if_free(session)  # the pages are read with no transaction open; what they gave is kept after
    pages = await read_by_site(fetch, rows, read)
    tried: set[str] = set()
    pairs = list(zip(rows, pages, strict=True))
    for start in range(0, len(pairs), DETAILS_WRITE_BATCH):
        if start:  # the turn is let go between groups, as in `keep_details`
            await db.release_if_free(session)
        await _write_group(session, pairs[start:start + DETAILS_WRITE_BATCH], now, tried, why)
    _retry_when_due(session, tried)


def pages_left(night: int, spent: int = 0) -> int | None:
    """How many pages of the night's number (`details_per_night`) are left after `spent`: none under 0, and no limit
    (None) when the number is negative."""
    return None if night < 0 else max(night - spent, 0)
