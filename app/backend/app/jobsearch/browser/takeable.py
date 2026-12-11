"""Who may take a browser item (see `browser/items.py` for the whole account of the browser's work): one place rules
it. A `Taker` is a kind of caller (a session of one worker, the app's own code-first worker, or a session offered the
owner's items alone), and three questions are put to the queue for it:

- `ask`: the items this taker may be handed now or within `WAIT_UP_TO`, in the order they are handed out, each with
  when it could be leased (the hand-out, `queue.free`, `queue.open_work`);
- `recheck`: the same rules over rows the caller already holds (the lease, under its lock), so whatever `ask` offers,
  `recheck` accepts;
- `backlog`: how many items wait for a worker and since when (the stall and the health line). A different question on
  purpose: it ignores claims, busy domains and cooling, and it adds the pool's hold and the stops that end later.

The owner's items (`owners_item`), the hold for a followed board's own reader (`held_for_feed`) and the
app's-code-only items live here once, each as one pair: the rule on a row and the same rule as a condition of a query
(the query only narrows what the rule on a row then decides). All three questions read only: no flush, no commit, no
release and no lock, so a process step
may call them (the callers read ahead as they always did)."""

import asyncio
import logging
import random
import uuid
from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from sqlalchemy import ColumnElement, and_, case, func, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app import db
from app.jobsearch import stages
from app.jobsearch.browser import pace, rested_page
from app.jobsearch.browser.pace import (
    BACKLOG,
    LEASED,
    LISTING,
    MAP,
    RANK,
    READ,
    RECORD,
    SOURCE,
    TRACK,
    WAIT_UP_TO,
    WAITING,
    WORK,
    WORKER,
)
from app.jobsearch.fetch import groups, host_stops
from app.jobsearch.gating import title_screen
from app.jobsearch.models import BrowserDomain, BrowserItem, Mission, Opportunity
from app.jobsearch.postings import text as posting_text
from app.jobsearch.postings.chase import YIELD_EVERY
from app.jobsearch.profile import store as profile_store
from app.jobsearch.work import availability, hand_outs
from app.jobsearch.work import hours as night
from app.sites import registry
from app.timeutil import aware, utc_now

#: What the app's code-first worker takes: the kinds it tries before any session.
CODE_KINDS = (SOURCE, READ, RECORD, LISTING)

#: The mission whose grid ("When it runs", docs/PRD.md 25.10) the queue's hand-outs follow: Read in your browser. A map
#: and a recording go in its ticked hours too.
MISSION = "read_browser"
#: The mission whose grid a board's page reads at the times its runbook names follow (`board_page_read`): Read the
#: employers' boards.
BOARD_MISSION = "read_boards"
#: The mission whose grid the code-only part of the queue follows (`follows_up`): Follow up. Read in your browser's grid
#: governs the rest (the owner, 2026-12-03: "yes to the split"). Both share one page browser, so hours that overlap
#: compete for it.
FOLLOW_MISSION = "followup"

log = logging.getLogger(__name__)
#: group -> (site, kinds) last logged as hidden by `held_groups`.
_last_hidden: dict[str, tuple[str | None, tuple[str, ...]]] = {}


# --- the rules, each once -----------------------------------------------------------------------------------------


def owners_item(row: Any) -> bool:
    """An item taken at any hour: one the owner waits on or asked for (priority 0, not a map or a recording: the
    sourcing and reading of a role they starred, moved to Ready to Launch before it was read or asked to have
    researched, Go's check of a posting). A job they added by its link is not: it, and the sourcing and reading of
    the role it made, wait for the next ticked hour like the backlog and go first in it (`pace.ADDED`, priority -1; the
    owner, 2026-11-23: "A job i add should wait unless its urgent. if it is i'll just tell you", PRD 52.9). Everything
    else is the backlog, work the app queued by itself (a role's sourcing or reading from a sweep, the chase or a
    nightly pass, a site's scan, a
    recording's repair): taken only in the ticked hours of the Read in your browser grid (`_owners_only`,
    `night.in_ticked`; the owner, 2026-11-04, which reverses the 2026-10-22 rule that a `SOURCE` or `READ` goes at any
    hour). A map or a recording is never taken at any hour, the owner's or not: the mapping and recording of a site
    the owner added (or asked a recording of) is queued at priority 0, which puts it first and outside the nightly
    budget, and goes only inside a ticked hour of that grid (`map_held`: the owner, 2026-11-23, "if i add a site, or
    ask you to add it, it waits until midnight. Thats the point of the timebox", which reverses the 2026-11-22 rule
    that they go at once; under the grid, the next ticked hour). The app's own also wait for room in the daily budget
    (`budget.hold`: the owner, 2026-11-22). One more kind of item is not the owner's and not taken by the Read in
    your browser grid: the page reads of a board read at set times (`board_page_read`, `taken_any_hour`), which follow
    the grid of Read the employers' boards. Run now or Wake up on the kind (`pool.owner_running`) and the door's
    `browser.try_item` still take a map or a recording at any hour."""
    return row.priority == 0 and row.kind not in MAP_WINDOW_KINDS


def owners_items():
    """`owners_item` as the condition of a query: the waiting items taken at any hour."""
    return and_(BrowserItem.priority == 0, BrowserItem.kind.not_in(MAP_WINDOW_KINDS))


#: The kinds that keep to the grid's hours, whoever asked: a map, and the recording that follows one (the owner,
#: 2026-11-22: the mapping runs in one daily window, and a recording loads the same heavy pages in the board's
#: browser; 2026-11-23: a site the owner added waits for it too). One rule for both: `map_held`.
MAP_WINDOW_KINDS = (MAP, RECORD)


def map_held(row: Any, window_open: bool = False) -> bool:
    """A map, or a recording, that waits for the grid's hours: handed out only inside it, or when the owner started the
    kind lately (Run now, Wake up). The owner's (priority 0: a site they added, a recording they asked for) needs only
    a ticked hour of the browser's grid (`window_open`); the app's own also needs room in the day's budget
    (`maps_open`). One not finished when the hour ends waits for the next ticked one, with no try used."""
    return row.kind in MAP_WINDOW_KINDS and not (window_open and row.priority == 0)


def maps_held(window_open: bool = False):
    """`map_held` as the condition of a query."""
    held = BrowserItem.kind.in_(MAP_WINDOW_KINDS)
    return and_(held, BrowserItem.priority != 0) if window_open else held


def _read_time_domains() -> tuple[str, ...]:
    """The registrable domains of the boards whose runbook names times to read them at (`read_times`): the one place
    that says whose page reads are taken at any hour."""
    return tuple(dict.fromkeys(host_stops.domain_of(h) for h in registry.read_time_hosts()))


def board_page_read(row: Any) -> bool:
    """A page read of a board the app reads at the times its runbook names (`read_times`): a `listing` item on that
    board's domain, the app's own code loading one posting's page. Taken in the ticked hours of the boards' grid
    (`BOARD_MISSION`: a time in an unticked hour waits for the next ticked one), until that board's queue is empty
    (the owner, 2026-11-19: the page reads run until the queue is empty), and no other domain's backlog is: a code
    worker still does not source and end roles all day (`_owners_only`)."""
    return row.kind == LISTING and row.domain in _read_time_domains()


def board_page_reads():
    """`board_page_read` as the condition of a query."""
    return and_(BrowserItem.kind == LISTING, BrowserItem.domain.in_(_read_time_domains()))


def taken_any_hour(row: Any, maps_open: bool = False, window_open: bool = False, boards_open: bool = False,
                   follow_open: bool = False) -> bool:
    """An item taken whatever the hour: the owner's (`owners_item`), a page read of a board read at set times
    (`board_page_read`) in a ticked hour of the boards' grid (`boards_open`), and, while a ticked hour of the browser's
    grid is open with room in the budget (`maps_open`), a map or a recording; the owner's alone while it is open
    without room (`window_open`), and the code-only slice (`follows_up`) in a ticked hour of the Follow up grid
    (`follow_open`). `held_for_feed` still holds the page reads while that board's search is read: it asks
    `owners_item` alone."""
    return owners_item(row) or (boards_open and board_page_read(row)) or (follow_open and follows_up(row)) or (
        row.kind in MAP_WINDOW_KINDS and (maps_open or (window_open and row.priority == 0)))


def taken_any_hours(maps_open: bool = False, window_open: bool = False, boards_open: bool = False,
                    follow_open: bool = False):
    """`taken_any_hour` as the condition of a query."""
    out = or_(owners_items(), board_page_reads()) if boards_open else owners_items()
    if follow_open:
        out = or_(out, follow_items())
    if maps_open:
        return or_(out, BrowserItem.kind.in_(MAP_WINDOW_KINDS))
    if window_open:
        return or_(out, and_(BrowserItem.kind.in_(MAP_WINDOW_KINDS), BrowserItem.priority == 0))
    return out


def follows_up(row: Any) -> bool:
    """An item of the code-only slice of the queue: the source, read or listing of a role in Followup needed that is not
    the owner's own data (`BrowserItem.code_only`, set by `queue._wanted`), and not one the owner waits on or asked for
    (`owners_item`: those go at any hour). The app's code takes it and no session does; it is taken in the ticked hours
    of the Follow up grid (`FOLLOW_MISSION`), and every other item that waits for a grid in those of Read in your
    browser."""
    return bool(row.code_only) and not owners_item(row)


def follow_items():
    """`follows_up` as the condition of a query."""
    return and_(BrowserItem.code_only.is_(True), not_(owners_items()))


def grid_of_item(code_only: bool) -> str:
    """The mission whose grid an item waits for: Follow up's for the code-only slice, else Read in your browser's."""
    return FOLLOW_MISSION if code_only else MISSION


async def mission_on(session: AsyncSession, owner: str, code_only: bool) -> bool:
    """Whether the mission that governs an item is on: Follow up's for the code-only slice, else Read in your browser's
    (`grid_of_item`; docs/PRD.md 25.10). A paused mission's items keep waiting; the other's are handed out."""
    state = await session.scalar(select(Mission.state).where(
        Mission.owner == owner, Mission.key == grid_of_item(code_only)))
    return state == "on"


async def missions_on(session: AsyncSession, owner: str) -> tuple[bool, bool]:
    """`(read_browser_on, followup_on)`, for the code worker, which takes the items of both."""
    return await mission_on(session, owner, False), await mission_on(session, owner, True)


def governed(row: Any, on: tuple[bool, bool]) -> bool:
    """Whether an item's own mission is on, given `missions_on`'s answer."""
    return on[1] if row.code_only else on[0]


def feed_reading() -> bool:
    """Whether a followed board's search is being read now (the board's own reader, `reader_now`: the one reader of the
    job search, run by the night's read or by the action door's read). It keeps its own clock for the board (PRD 32.6)
    and neither reads nor writes the queue's while it runs, so a page the queue loaded meanwhile would double the pace
    the board sees; as it ends it leaves one page gap on the queue's (`guest._leave_the_page_gap`)."""
    board = registry.board_reader("guest")  # it reads postings, which read the queue
    return board is not None and board.reader_now() is not None


#: How long after the night's read began the queue still waits for the followed board's search step to run: the step
#: is the read's first after the stops and scores are kept current, so it comes within minutes; a read that died
#: before it must not hold the board's items for good.
FEED_DUE_WITHIN = timedelta(hours=1)


async def feed_awaited(session: AsyncSession, owner: str, now: datetime) -> bool:
    """Whether the night's read has begun and its followed-board search step has neither run nor been refused: the
    read's process is open and holds no `board_feed` answer yet (the step answers even when it made no request, was
    refused or failed in part; a step that fails ends the process). The board's own items wait for that step, so the
    queue's first request of the night to the board is not the one that draws the night's refusal and stops the
    search (diagnosis F4: three nights in a row the queue's first request was refused and the search never read).
    Reads one process row; takes no turn."""
    from process_engine.models import RUNNING, WAITING, ProcInstance

    from app.jobsearch import process
    from app.jobsearch.missions import boards_night  # the missions read the queue, which reads this module

    if registry.board_reader("guest") is None:
        return False
    row = (await session.execute(select(ProcInstance.data, ProcInstance.created_at).where(
        ProcInstance.process_key == process.READ_BOARDS, ProcInstance.subject == boards_night._subject(owner),
        ProcInstance.status.in_((RUNNING, WAITING))).order_by(ProcInstance.created_at.desc()).limit(1))).first()
    if row is None:
        return False
    began = aware(row.created_at)
    if began is not None and now - began > FEED_DUE_WITHIN:
        return False
    return "board_feed" not in (row.data or {})


async def feed_held(session: AsyncSession, owner: str, now: datetime) -> bool:
    """The followed board's own items wait: its search is being read now (`feed_reading`) or is still to run today
    (`feed_awaited`)."""
    return feed_reading() or await feed_awaited(session, owner, now)


def held_for_feed(row: Any) -> bool:
    """Whether an item of the app's queue waits for the read of a followed board's search to end (`feed_reading`):
    one that would load a page on that board (`pace.follow_domains`) and is not the owner's own (`owners_item`,
    priority 0: a star, a move to Ready to Launch, a research they asked for: those are the owner's and go on). Nothing
    is lost; the item is handed out when the read ends (docs/PRD.md 48.14)."""
    return row.domain in pace.follow_domains() and not owners_item(row)


def _held_for_feed_items():
    """`held_for_feed` as the condition of a query."""
    return and_(BrowserItem.domain.in_(pace.follow_domains()), not_(owners_items()))


def board_posting_read(row: Any) -> bool:
    """A `source` or `read` of a posting on a board only its own browser reads: the app's code opens that board's page
    in a launch of it with no window. Taken only inside the ticked hours of the Read in your browser grid, whoever
    asked (the owner, 2026-11-20: not at any hour, one launch at a time), held outside them with no try used."""
    return row.kind in (SOURCE, READ) and (registry.own_browser(row.domain) or registry.own_browser(row.link))


def board_posting_reads():
    """`board_posting_read` as the condition of a query, by the domains of the hosts of those boards."""
    hosts = tuple(dict.fromkeys(host_stops.domain_of(h) for h in registry.own_browser_hosts()))
    return and_(BrowserItem.kind.in_((SOURCE, READ)), BrowserItem.domain.in_(hosts))


def board_unusable() -> Any:
    """The board's guest reader (a module of the registry's board code) when the board's own browser cannot be used
    now (signed out, or not set up), else None: the one question the hold below asks, so the code worker neither leases
    nor hands back every 40 seconds what only that browser can read (the owner, 2026-11-23: the board's reader follows
    the signed-in path when it is signed in, and the public one when it is signed out; PRD 48.20). A install with no
    board code has no reader and the hold is off. Never cached: the next ask after the owner signs in sees it usable.
    Reads a profile file, no database turn."""
    own_reader, guest = registry.board_reader("signed_in"), registry.board_reader("guest")
    if own_reader is None or guest is None or own_reader.own_browser():
        return None
    return guest


def waits_for_sign_in(row: Any, guest: Any, settings: Any) -> bool:
    """Whether an item of the board's own browser has no way to be read while that browser is unusable (`board_unusable`
    names the guest reader, `guest.public_path` says what has one): a page read (`listing`), and a `read` or `source` of
    a posting while the owner has not switched the guest reader on. It waits, with no try used and no lease, until the
    owner signs in again; the code worker takes it up by itself then."""
    return (row.kind in (SOURCE, READ, LISTING) and registry.own_browser(row.link)
            and not guest.public_path(row.kind, settings))


def without_sign_in_waits(wanted: dict, settings: Any) -> dict:
    """`wanted` (the queue's pieces of work by (kind, target)) without the items that would wait for the board's own
    browser to be signed in: while it is unusable (`board_unusable`), an item that only that browser can read
    (`waits_for_sign_in`) is not queued, and a waiting one is dropped by the plan (it is made again, with no try
    used, if that browser is ever usable). Nothing waits for a sign-in the owner will not make (the owner, 2026-11-27:
    "I'm not going to sign in to [the board]. Either we use the public or we avoid it. If something is hinging on that,
    we need to find a new path forward."): the role goes on by the employer's own site (`sourced.source_held`,
    `sourced.lookup_own_boards`)."""
    if not wanted or (closed := board_unusable()) is None:
        return wanted
    return {(kind, target): spec for (kind, target), spec in wanted.items()
            if not waits_for_sign_in(SimpleNamespace(kind=kind, link=spec["link"]), closed, settings)}


def code_first(row: Any) -> bool:
    """Whether the app's code tries this item before a session: every `read`, every `source` (on any job board's
    listing code finds where Apply leads, the owner, 2026-11-25; at an employer's own posting page it reads it and,
    when it holds the whole posting, sources the role at it), and every `record` and `listing` (which only the app's
    code does: no session takes one, `browser/recipes/record.py`, `browser/code.py` `listing_by_code`). An item that
    is `code_only` (a Followup needed role's `source`) is the app's code's on any domain: no session is ever handed
    it. So is every item whose link is on a board only its own browser reads: code reads it in the site's own browser,
    or it waits."""
    return row.kind in (READ, RECORD, LISTING, SOURCE) or row.code_only or registry.own_browser(row.link)


def code_owns(row: Any) -> bool:
    """Whether the item is a posting `read`, or a `source` (one made before the app's code sourced such a posting
    itself, and still open), on a job system whose reader code has: never a session's, whatever code has tried before
    (`code_at`): a pass on, a time out or a lease held leave it for code to try again (PRD 28.5c, found on the night of
    2026-11-25: 36 such items went to sessions, which waited out the job system's page lease and ran out their time
    box). A system with no reader, or whose reader lists no board, is as before."""
    if row.kind not in (READ, SOURCE) or not row.link:
        return False
    from app.jobsearch import ats  # the browser's modules import this one
    from app.jobsearch.browser import reader

    found = ats.parse(row.link)
    return found is not None and reader.code_reads(found)


def _code_waits(row: Any) -> bool:
    """Whether the item still waits for the app's code to try it (so no session is given it yet)."""
    return code_first(row) and row.code_at is None


def _unheld(scope: Collection[str]):
    """The SQL condition for an item the scope does not hold (a held one is no stall: nothing may take it)."""
    return or_(BrowserItem.last_note.is_(None), BrowserItem.last_note != pace.held_note(scope))


async def _owner_running(session: AsyncSession, owner: str, worker: str, now: datetime) -> bool:
    """Whether the owner started this kind of worker lately (Run now, Wake up, Go): what they start runs on any day."""
    from app.jobsearch.pool import core as pool  # the pool reads the queue; imported here, never at the top

    return bool(await pool.owner_running(session, owner, worker, now))


async def _ticked(session: AsyncSession, owner: str, settings: Any, mission: str,
                  now: datetime | None) -> bool:
    """Whether the schedule may hand out `mission`'s scheduled items now: a ticked hour of its grid and search activity
    not paused (docs/PRD.md 25.10: "Pause search activity" stops everything the schedule starts, the browser's queue
    included; what the owner started goes on). The owner's own items never ask it."""
    from app.jobsearch.work import schedule_gate  # as `_owners_only`

    return night.in_ticked(settings, mission, now) and not await schedule_gate.paused(session, owner)


async def _ticked_all(session: AsyncSession, owner: str, settings: Any, missions: tuple[str, ...],
                      now: datetime | None) -> tuple[bool, ...]:
    """`_ticked` for each of `missions`, the pause read once (a hand-out asks three grids and one fact)."""
    from app.jobsearch.work import schedule_gate  # as `_ticked`

    running = not await schedule_gate.paused(session, owner)
    return tuple(running and night.in_ticked(settings, m, now) for m in missions)


async def _owners_only(session: AsyncSession, owner: str, worker: str, now: datetime) -> bool:
    """Whether workers of this kind take only the owner's items now (`owners_item`): outside the ticked hours of the
    Read in your browser grid (`night.in_ticked`), unless the owner started this kind lately (Run now, Wake up, Go:
    `pool.owner_running`).
    Otherwise a session handed out for one of the owner's items would take the app's own, and the code-first worker
    would source and end roles all day, and a morning's chase would be handed out at midday and keep the browser
    open."""
    from app.jobsearch.pool import core as pool  # the pool reads the queue; imported here, never at the top

    if await pool.owner_running(session, owner, worker, now):
        return False
    return not await _ticked(session, owner, (await profile_store.current(session, owner)).settings, MISSION, now)


async def _maps_open(session: AsyncSession, owner: str, worker: str, now: datetime) -> bool:
    """Whether the maps the app queued itself may be handed out now: inside a ticked hour of the Read in your browser
    grid (`night.in_ticked`) and with room in the daily budget (`budget.hold`: the owner, 2026-11-22, the maps are part
    of it), or the owner started this kind lately (`pool.owner_running`)."""
    from app.jobsearch.pool import budget  # the pool reads the queue; imported here, never at the top
    from app.jobsearch.pool import core as pool

    if await pool.owner_running(session, owner, worker, now):
        return True
    if not await _ticked(session, owner, (await profile_store.current(session, owner)).settings, MISSION, now):
        return False
    return await budget.hold(session, owner, now) is None


async def _window_open(session: AsyncSession, owner: str, worker: str, now: datetime) -> bool:
    """Whether the owner's maps and recordings (priority 0) may be handed out now: inside a ticked hour of the Read in
    your browser grid, whatever the room in the daily budget (they sit outside it), or the owner started this kind
    lately."""
    from app.jobsearch.pool import core as pool  # as `_maps_open`

    if await pool.owner_running(session, owner, worker, now):
        return True
    return await _ticked(session, owner, (await profile_store.current(session, owner)).settings, MISSION, now)


async def _boards_open(session: AsyncSession, owner: str, worker: str, now: datetime) -> bool:
    """Whether a board's page reads at set times (`board_page_read`) may be handed out now: inside a ticked hour of the
    Read the employers' boards grid, or the owner started this kind lately."""
    if await _owner_running(session, owner, worker, now):
        return True
    return await _ticked(session, owner, (await profile_store.current(session, owner)).settings, BOARD_MISSION, now)


async def _follow_open(session: AsyncSession, owner: str, worker: str, now: datetime) -> bool:
    """Whether the code-only slice (`follows_up`) may be handed out now: inside a ticked hour of the Follow up grid, or
    the owner started this kind lately."""
    if await _owner_running(session, owner, worker, now):
        return True
    return await _ticked(session, owner, (await profile_store.current(session, owner)).settings, FOLLOW_MISSION, now)


async def _scheduled_open_since(session: AsyncSession, owner: str, worker: str, now: datetime) -> datetime | None:
    """When the scheduled items (the backlog: a scan, a role's sourcing or reading the app queued by itself, a
    recording's repair; never a map, which goes only in a ticked hour) of this kind of worker became takeable: the
    start of the ticked block now, or when the owner started the kind, whichever is earlier. None when nothing marks it
    (every hour is ticked, or the items are not takeable now: `_owners_only`). A scan that has been ready
    since the afternoon has waited for a worker only since then."""
    from app.jobsearch.pool import core as pool  # the pool reads the queue; imported here, never at the top

    opened: list[datetime] = []
    if await pool.owner_running(session, owner, worker, now) and (
            asked := aware(await pool.owner_started_at(session, owner, worker))) is not None:
        opened.append(asked)
    settings = (await profile_store.current(session, owner)).settings
    if (began := night.block_began(settings, MISSION, now)) is not None:
        opened.append(began)
    return min(opened, default=None)


def _free_at(row: Any, domain_pace: BrowserDomain | None, now: datetime, group_pace: Any = None) -> datetime:
    """When an item could be leased, its domain free of other workers: its own wait, the domain's cooling and its
    next page, and its read group's next page."""
    times = [aware(row.next_at) or now]
    if domain_pace is not None:
        times += [t for t in (aware(domain_pace.cool_until), aware(domain_pace.next_page_at)) if t is not None]
    if group_pace is not None and (t := aware(group_pace.next_page_at)) is not None:
        times.append(t)
    return max(times)


#: How many roles of the open-seat window are looked at for a hold at once (`challengers`).
WINDOW_BATCH = 100


@dataclass
class Looked:
    """What `challengers` read about the open-seat window's roles, for the card's ledger (`deck.ledger_of_stored`) to
    use as it is: the roles, where each stands (`placement.load`) and which are already read, so the page asks the
    database for none of them twice."""

    roles: dict[uuid.UUID, Opportunity] = field(default_factory=dict)
    standing: dict[uuid.UUID, Any] = field(default_factory=dict)
    read: set[uuid.UUID] = field(default_factory=set)


async def challengers(session: AsyncSession, owner: str, size: int,
                       ids: Collection[uuid.UUID] | None = None, *, looked: Looked | None = None
                       ) -> dict[uuid.UUID, int]:
    """The challengers (docs/PRD.md 24.15b, 1), by role id with the card's number: the unread First Impression roles
    whose stored number (`Opportunity.queue_points`, the number the card and the list sort by) is above the bar, the
    weakest number on deck once Second Impression holds `size` numbered roles (a role on deck with no number holds no
    seat: the one definition of `deck.bar_of`, deep review 2, item 48). While it has open seats there is no bar, and the
    challengers are the best as many roles as there are seats: counted over the roles the walk works, in the walk's
    order, so a role it does not work (one already read, or one the employer gap or a missing fact holds) takes no seat
    of the window and never crowds an unread role out of its number (item 50); such a role is in the answer all the
    same, as a read role the gap holds is shown on its card (`deck.gap_held_reads`). It is the bar of `deck.bar_of`
    put as one statement, which a test holds to it.
    The answer is as long as the challengers are (above the bar) or the seats are open, whatever the roles asked about;
    with `ids`, only these are kept. With `looked`, what is read about the window's roles is left in it. Reads only."""
    from app.jobsearch.pipeline import deck, placement  # the deck reads this module's neighbours; never at the top
    from app.jobsearch.research import analysis

    if ids is not None and not ids:
        return {}
    deck_roles = and_(Opportunity.owner == owner, Opportunity.status == stages.SECOND_IMPRESSION,
                      Opportunity.queue_points > 0)
    held = select(func.count()).where(deck_roles).scalar_subquery()
    weakest = select(func.min(Opportunity.queue_points)).where(deck_roles).scalar_subquery()
    full = held >= size
    base = select(Opportunity.id, Opportunity.queue_points, full, size - held).where(
        Opportunity.owner == owner, Opportunity.status == stages.FIRST_IMPRESSION, Opportunity.queue_points > 0,
        posting_text.role_holds_posting_text_sql())  # no text of the posting, no number, no challenge (24.24)
    out: dict[uuid.UUID, int] = {}
    # One statement answers both ways: the seats' state rides on each row, and a full deck's batch is every role above
    # the bar (no limit), so a board with open seats and fewer than a batch of roles asks once.
    rows = (await session.execute(
        base.where(or_(not_(full), Opportunity.queue_points > weakest))
        .order_by(Opportunity.queue_points.desc(), Opportunity.id)
        .limit(case((full, 1_000_000), else_=WINDOW_BATCH)))).all()
    if rows and rows[0][2]:
        out = {r.id: r.queue_points for r in rows}
    elif rows:
        left, at = max(rows[0][3], 0), 0
        while left > 0:
            if at:
                rows = (await session.execute(base.order_by(Opportunity.queue_points.desc(), Opportunity.id)
                                              .offset(at).limit(WINDOW_BATCH))).all()
                if not rows:
                    break
            at += len(rows)
            roles = (await session.scalars(select(Opportunity).where(db.among(Opportunity.id, [r.id for r in rows]))
                                           .options(load_only(*deck.LEDGER_COLUMNS)))).all()
            standing = await placement.load(session, owner, roles, placement.Purpose.QUEUE)
            read = await analysis.reads(session, [r.id for r in rows])
            if looked is not None:
                looked.roles.update({r.id: r for r in roles})
                looked.standing.update(standing)
                looked.read |= read
            no_seat = {i for i, p in standing.items() if p.off_deck} | read
            for row in rows:
                out[row.id] = row.queue_points
                if row.id not in no_seat:
                    left -= 1
                    if left == 0:
                        break
            if len(rows) < WINDOW_BATCH:
                break
    if ids is not None:
        keep = set(ids)
        out = {i: n for i, n in out.items() if i in keep}
    return out


async def numbers_of(session: AsyncSession, owner: str, rows: Iterable[Any], size: int | None = None
                     ) -> dict[uuid.UUID, int]:
    """The challengers' numbers (`challengers`) of the roles these items are about, for the items that are the app's own
    to queue (priority above 0: the owner's are first whatever the number). `size` is Second Impression's, the
    profile's when not given. Reads only, and the roles: a caller holding the mission's row asks before it."""
    ids = {r.role_id for r in rows if getattr(r, "role_id", None) is not None and r.priority > 0}
    if not ids:
        return {}
    if size is None:
        size = (await profile_store.current(session, owner)).settings.second_impression_size
    return await challengers(session, owner, size, ids)


async def matches_of(session: AsyncSession, owner: str, rows: Iterable[Any]) -> dict[uuid.UUID, int]:
    """For the items of the app's own queueing (priority above 0) about a Followup needed role: how many of the words of
    the owner's target titles (`title_screen`, the words the title screen counts) its title holds, by role id; 0 for a
    title with none. The chase goes by it, best title first (docs/PRD.md 32.6; the owner, 2026-11-30). Other roles are
    not in the answer. Reads only, and the roles: a caller holding the mission's row asks before it."""
    ids = {r.role_id for r in rows if getattr(r, "role_id", None) is not None and r.priority > 0}
    if not ids:
        return {}
    titles = (await session.execute(select(Opportunity.id, Opportunity.title).where(
        Opportunity.owner == owner, Opportunity.status == stages.FOLLOWUP_NEEDED, Opportunity.id.in_(ids)))).all()
    if not titles:
        return {}
    words = title_screen.for_criteria((await profile_store.current(session, owner)).criteria)
    return {t.id: len(words & set(title_screen.words_of(t.title))) for t in titles}


def _order(row: Any, night_key: str = "", points: int | None = None, matched: int | None = None) -> tuple:
    """The order items are handed out in: what the owner waits on or added first (priority 0 and -1); then the work of
    a challenger, by its number across source, lookup and read, best first (`points`: docs/PRD.md 24.15b, 5; the owner,
    2026-11-28: "treat it as one queue"), ahead of the backlog flag, because a followed board's lookups carry it; then
    the backlog (`BACKLOG`) last of all; then by kind (a source or a followed board's page read, then read, then scan),
    what the owner waits on first, then, for a source or a read of the app's own queueing, an order drawn anew each
    night (`night_key`: the same all night, not the same twice running; the owner, 2026-11-24: the order of the reads
    must be random, not the youngest role first), except a Followup needed role's (`matched`: the words of the owner's
    target titles its title holds, `matches_of`): most words first, then the youngest (PRD 32.6, the owner,
    2026-11-30); the site scanned longest ago, or never mapped, first."""
    when = aware(row.order_at)
    stamp = when.timestamp() if when is not None else 0.0
    made = aware(row.created_at) or datetime.min.replace(tzinfo=UTC)
    if row.priority > 0 and points is not None:
        return (1, -points, RANK[row.kind], made.timestamp())
    if row.kind in (SOURCE, READ, LISTING) and row.priority > 0 and matched is not None:
        within = (when is None, -matched, -stamp)
    elif row.kind in (SOURCE, READ, LISTING):
        within = (when is None, random.Random(f"{night_key}|{row.id}").random() if row.priority > 0 else -stamp)
    else:
        within = (when is not None, stamp)
    return (0 if row.priority <= 0 else 2, row.priority >= BACKLOG, RANK[row.kind], row.priority, *within,
            made.timestamp())


#: The columns of a waiting item that `ask` reads to order it and judge whether it can be handed out (`_order`,
#: `_free_at`, `owners_item`, `held_for_feed`, `_code_waits` and `host_stops.item_key`), and `target`, which the
#: callers and the tests name it by. `ask` returns these and nothing else, as plain rows and not as `BrowserItem`s:
#: nothing it hands back is written (a caller that leases an item takes the row again, whole and locked: `pace.whole`,
#: or `as_read.lock` in `items._pick`), and an instance of the model for each of thousands of waiting items was a third
#: of its cost. A row has the attribute of each name here and no other.
READY_COLUMNS = (BrowserItem.id, BrowserItem.kind, BrowserItem.target, BrowserItem.domain, BrowserItem.link,
                 BrowserItem.priority, BrowserItem.order_at, BrowserItem.next_at, BrowserItem.code_at,
                 BrowserItem.created_at, BrowserItem.code_only, BrowserItem.role_id)


# --- who is asking ------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Taker:
    """A caller that may be handed browser items. `kinds` is `WORK[worker]` (narrowed by a session's track) or
    `CODE_KINDS`. `code_first`: the app's own code-first worker, which takes only what code has still to try; a session
    takes only what code has tried (or never tries) while the code-first worker runs. `owners_only`: True, only the
    owner's items (`owners_item`); False, any; None leaves it to the hour and to whether the owner started this kind
    lately, decided when the taker is asked (`decided`). `claimed`: the claims that are this session's own
    (`hand_outs`, path 47): an item claimed for another session that has not leased yet is held for it, and so is its
    domain."""

    owner: str
    worker: str
    kinds: tuple[str, ...]
    code_first: bool = False
    owners_only: bool | None = None
    #: Whether the maps the app queued itself are handed out (`map_held`): None leaves it to the grid's hours and to
    #: whether the owner started this kind lately, decided with `owners_only` (`decided`); a taker given `owners_only`
    #: takes the maps with everything (False) or not at all (True: the owner's items alone).
    maps_open: bool | None = None
    #: Whether the owner's own maps and recordings (priority 0) are handed out: inside the grid's hours with or without
    #: room in the nightly budget, or the owner started this kind lately. None is worked out from the clock.
    window_open: bool | None = None
    #: Whether the page reads of a board read at set times (`board_page_read`) are handed out: inside a ticked hour of
    #: the boards' grid, or the owner started this kind lately. None is worked out from the clock.
    boards_open: bool | None = None
    #: Whether the code-only slice of the queue (`follows_up`) is handed out: inside a ticked hour of the Follow up
    #: grid, or the owner started this kind lately; a taker given `owners_only=False` takes everything. None is worked
    #: out from the clock.
    follow_open: bool | None = None
    claimed: frozenset[uuid.UUID] = frozenset()

    @staticmethod
    def session(owner: str, worker: str, *, track: str | None = None, claimed: Collection[uuid.UUID] = (),
                owners_only: bool | None = None) -> "Taker":
        """A session of this kind of worker, on this track (None: every kind it takes). An unknown worker raises."""
        kinds = tuple(k for k in WORK[worker] if track is None or TRACK[k] == track)
        return Taker(owner, worker, kinds, owners_only=owners_only, claimed=frozenset(claimed))

    @staticmethod
    def code(owner: str) -> "Taker":
        """The app's own code-first worker (`browser/code.py`)."""
        return Taker(owner, WORKER, CODE_KINDS, code_first=True)

    @staticmethod
    def owners(owner: str, worker: str, *, claimed: Collection[uuid.UUID] = ()) -> "Taker":
        """A session of this kind of worker, offered only the owner's items (`queue.free` with scope "owners")."""
        return Taker.session(owner, worker, claimed=claimed, owners_only=True)

    async def decided(self, session: AsyncSession, now: datetime | None) -> "Taker":
        """This taker with `owners_only` settled for `now` (as it stands when already settled): a caller that asks twice
        (the read before the lock and the one under it) settles it once and compares the takers."""
        taker = self
        if taker.owners_only is not None:
            if taker.maps_open is None:
                taker = replace(taker, maps_open=not taker.owners_only)
            if taker.window_open is None or taker.boards_open is None or taker.follow_open is None:
                settings = (await profile_store.current(session, self.owner)).settings
                if taker.window_open is None:
                    taker = replace(taker, window_open=bool(taker.maps_open) or await _ticked(
                            session, self.owner, settings, MISSION, now))
                if taker.boards_open is None:
                    taker = replace(taker, boards_open=await _ticked(session, self.owner, settings, BOARD_MISSION, now))
                if taker.follow_open is None:
                    taker = replace(taker, follow_open=not taker.owners_only or await _ticked(
                        session, self.owner, settings, FOLLOW_MISSION, now))
            return taker
        from app.jobsearch.pool import core as pool  # as `_owners_only`

        if await pool.owner_running(session, self.owner, self.worker, now):  # one read settles both questions
            return replace(self, owners_only=False, maps_open=True, window_open=True, boards_open=True,
                           follow_open=True)
        from app.jobsearch.pool import budget  # as above

        settings = (await profile_store.current(session, self.owner)).settings
        window, boards, follow = await _ticked_all(
            session, self.owner, settings, (MISSION, BOARD_MISSION, FOLLOW_MISSION), now)
        maps_open = window and await budget.hold(session, self.owner, now) is None
        return replace(self, owners_only=not window, maps_open=maps_open, window_open=window, boards_open=boards,
                       follow_open=follow)


# --- the questions ------------------------------------------------------------------------------------------------


async def ask(session: AsyncSession, taker: Taker, now: datetime) -> list[tuple[Any, datetime]]:
    """The waiting items of the taker's kinds on a domain no worker is on, in the order they are handed out, each with
    when it could be leased (only those within `WAIT_UP_TO`). A code-first taker gets only the items the app's code has
    still to try first; else, while the code-first worker runs, only those it has tried (or never tries). An item
    claimed for a session that has not started on it (`hand_outs.py`, path 47) is held for that session, and so is its
    domain: nobody else is given either, except the session whose claim it is (`taker.claimed`). While a followed
    board's search is being read (`feed_reading`) the backlog's items on it are left out (`held_for_feed`). Each
    item is a row of `READY_COLUMNS`."""
    # A taker asked for the owner's items alone (`Taker.owners`) sees a narrower queue than the full ask of its kind:
    # its note would replace the full ask's (`groups.set_ready` keeps one per kind of taker) and tell the turns
    # waiting for a lease that a group is not ready.
    scoped = taker.owners_only is True
    taker = await taker.decided(session, now)
    code, mine, maps_open = taker.code_first, bool(taker.owners_only), bool(taker.maps_open)
    window_open, boards_open, follow_open = bool(taker.window_open), bool(taker.boards_open), bool(taker.follow_open)
    query = select(*READY_COLUMNS).where(
        BrowserItem.owner == taker.owner, BrowserItem.state == WAITING, BrowserItem.kind.in_(list(taker.kinds)),
        BrowserItem.next_at <= now + WAIT_UP_TO)
    if code:
        # `_judge` keeps only those the code has yet to try; an item only the code takes is tried whenever it is due
        query = query.where(or_(BrowserItem.code_at.is_(None), BrowserItem.code_only.is_(True),
                                BrowserItem.kind.in_((READ, SOURCE))))  # `_judge` keeps the ones code owns
    else:
        query = query.where(BrowserItem.code_only.is_(False))  # no session is ever handed one
    if mine:
        # the owner's, a board's page reads, a map
        query = query.where(taken_any_hours(maps_open, window_open, boards_open, follow_open))
    if not follow_open:
        query = query.where(not_(follow_items()))  # the code-only slice waits for the Follow up grid's hours
    if not maps_open:
        query = query.where(not_(maps_held(window_open)))  # maps and recordings wait for the grid's hours
    rows = (await session.execute(query)).all()
    # What the filters above left out `_judge` would drop whatever the domains say, so only the survivors' domains and
    # host-stop keys are read (the code-first and owner's reads of the idle poll cost every domain's rows).
    return await _judge(session, taker, rows, now, only_these=code or mine, report=not scoped)


async def handable(session: AsyncSession, owner: str, worker: str, now: datetime | None, *,
                   mine: Collection[uuid.UUID] = (), scope: str | None = None) -> set[uuid.UUID]:
    """The ids of the items a session of this kind of worker, started now, could be handed at once: what the session's
    own `next_item` takes (`ask` over a taker settled for the hour as it settles it, and only the items due now). The
    hand-out claims only these, so no session is started for an item it would be told it cannot take. `scope` "owners":
    only the owner's items. The grids and the owner's asks are read at `now` as given, None meaning the clock they read
    themselves (one moment for the hand-out and for this check, as `next_item` reads them)."""
    own = frozenset(mine)
    taker = Taker.owners(owner, worker, claimed=own) if scope == "owners" else Taker.session(owner, worker, claimed=own)
    taker = await taker.decided(session, now)
    at_now = now or utc_now()
    return {row.id for row, at in await ask(session, taker, at_now) if at <= at_now}


async def recheck(session: AsyncSession, taker: Taker, rows: Iterable[Any], now: datetime, *,
                  numbers: dict[uuid.UUID, int] | None = None,
                  matches: dict[uuid.UUID, int] | None = None) -> list[tuple[Any, datetime]]:
    """`rows` (items the caller already holds: a `BrowserItem` or a row of `READY_COLUMNS`) put in hand-out order and
    kept only if the taker may be handed them: what `ask` offers, `recheck` accepts. The domains the workers are on,
    the claims and the pace are read now, for the domains of `rows` alone (the hand-out looking at the few it will
    lock). `numbers` and `matches`: as `_judge`'s, for a caller under the lock."""
    return await _judge(session, taker, rows, now, only_these=True, numbers=numbers, matches=matches)


def held_groups() -> set[str]:
    """The read groups some task of this program holds the lease of now (a night's read, a visit, a session's or a code
    worker's page load: `fetch/groups.py`). Read only. A group so held is offered to no taker, since a read of it
    would only wait for the lease and, for a code worker, wait out its wall. Each change in what is held is logged
    once (`_log_hidden`), so a night's quiet group names its holder."""
    held = groups.held_sites()
    _log_hidden(held)
    return held


def _log_hidden(held: set[str]) -> None:
    """One INFO line for each group newly hidden, or whose holder changed: the group, the site holding its lease and
    the kinds of read that hold it (names only: no row data, no address). A group no longer held is forgotten."""
    leases = getattr(groups, "_LEASES", {}).get(asyncio.get_running_loop(), {})
    now = {}
    for key in held:
        lease = leases.get(key)
        now[key] = (getattr(lease, "site", None), tuple(getattr(lease, "holders", ())))
    for key in [k for k in _last_hidden if k not in now]:
        del _last_hidden[key]
    for key, who in now.items():
        if _last_hidden.get(key) != who:
            _last_hidden[key] = who
            log.info("read group %s is hidden from the queue: its lease is held by site %s (%s)",
                     key, who[0] or "?", ",".join(who[1]) or "?")


async def _busy_domains(session: AsyncSession, taker: Taker, now: datetime) -> set[str]:
    """The domains a worker is on (a leased item) or that are claimed for another session at `now` (`hand_outs`)."""
    busy = set((await session.scalars(select(BrowserItem.domain).where(
        BrowserItem.owner == taker.owner, BrowserItem.state == LEASED))).all())
    claimed = await hand_outs.held_of_kinds(session, taker.owner, hand_outs.BROWSER_KINDS, now) - taker.claimed
    if claimed:
        busy |= set((await session.scalars(select(BrowserItem.domain).where(BrowserItem.id.in_(claimed)))).all())
    return busy


async def busy_groups(session: AsyncSession, taker: Taker, now: datetime) -> set[str]:
    """The read groups a worker is on, or that are claimed for another session, at `now`: what `ask` holds back for
    this taker whatever the pace. A caller that asks as of a later moment (`items._paced_ahead`) reads these at the real
    moment, since a claim's lease would have run out by then. Read only."""
    return {groups.group_of_host(d) for d in await _busy_domains(session, taker, now)}


async def _judge(session: AsyncSession, taker: Taker, rows: Iterable[Any], now: datetime, *,
                 only_these: bool, numbers: dict[uuid.UUID, int] | None = None,
                 matches: dict[uuid.UUID, int] | None = None, report: bool = False) -> list[tuple[Any, datetime]]:
    """The rules, over `rows`: the domain no worker is on or claimed for another session, not stopped, in scope, within
    the code-first rule and the owner's items, and free within `WAIT_UP_TO`. The domains the workers are on, the claims
    and the pace are read now, whatever `rows` were read when; `only_these` reads them for the domains of `rows`
    alone. `numbers` are the challengers' numbers of these rows (`numbers_of`), read by a caller that may not read the
    roles now (the lease holds the mission's row); read here when not given. `matches` likewise (`matches_of`).
    `report` (a full `ask`, never a `recheck`): the groups this taker has an item it could be handed now in, the pace
    counted and a job system's held lease not, are told to `groups.set_ready`, so a board's turn waits for the lease
    while an item of its job system could run (the owner, 2026-12-03: the card further right goes first)."""
    taker = await taker.decided(session, now)
    owner, code, mine, maps_open = taker.owner, taker.code_first, bool(taker.owners_only), bool(taker.maps_open)
    window_open, boards_open, follow_open = bool(taker.window_open), bool(taker.boards_open), bool(taker.follow_open)
    rows = list(rows)
    # One read at a time in a read group (`fetch/groups.py`: a job system's domains are one group): the groups
    # the leased
    # and the claimed items are on. Few rows (a worker holds one each), so they are read whole.
    busy = await _busy_domains(session, taker, now)
    group_of: dict[str, str] = {}

    def group(domain: str | None) -> str:
        return group_of.setdefault(domain or "", groups.group_of_host(domain))

    def group_key(row: Any) -> str:
        return group(host_stops.host_of_key(host_stops.item_key(row)))

    busy_groups = {group(d) for d in busy}
    held = held_groups()  # a held lease hides its group's items, which still count as ready for `set_ready`
    # an item's stop or rest is kept under its host's key and under its job system's group key (`host_stops.held`): both
    # are read, or a tenant host with no rest of its own is leased all night while its system rests
    # (and the key of the host a board's key sits on: a refusal of the host as a whole holds every board on it)
    domains = {d for row in rows for d in (row.domain, host_stops.item_key(row), group_key(row), group(row.domain),
                                           host_stops.host_level(host_stops.item_key(row)))
               if d is not None} if only_these else None
    paces_q = select(BrowserDomain).where(BrowserDomain.owner == owner)
    if domains is not None:
        paces_q = paces_q.where(BrowserDomain.domain.in_(domains))
    paces = {p.domain: p for p in (await session.scalars(paces_q)).all()}
    group_paces: dict[str, Any] = {}
    if rows:
        from app.jobsearch.models import ReadGroup

        group_paces = {g.group_key: g for g in (await session.scalars(select(ReadGroup).where(
            ReadGroup.owner == owner, ReadGroup.group_key.in_({group(r.domain) for r in rows})))).all()}
    # The hosts a refusal stopped (for good, or until the first ticked hour after the pause): with none, an item's host
    # is not even worked out.
    stopped = {key for key, domain_pace in paces.items() if host_stops.in_force(domain_pace, now)}
    reading = await feed_held(session, owner, now)
    refused = bool(registry.own_browser_hosts())
    settings = (await profile_store.current(session, owner)).settings
    scope = tuple(settings.browser_domains)  # the owner's websites the browser may work on (empty: every one)
    by_day = refused and not night.in_ticked(settings, MISSION, now)
    unavailable = bool(registry.current().problems)  # a runbook that did not load leaves its hosts alone (design 2.4a)
    closed = board_unusable() if code and refused else None  # once per ask: the next ask after a sign-in sees it usable
    night_key = night.day_of(now).isoformat()  # the order of the day's items is drawn from it (the owner's date)
    kept = []
    kept_held = []
    paged: set[uuid.UUID] = set()
    slots: dict[str, float] = {}

    def free_at(row: Any) -> datetime:
        """`_free_at`, and for a code worker's item of a job system read plain, the group's plain pace slot too: an
        item whose slot is far off is not taken (it would sleep out the worker's wall and come back untried), and is
        taken once the slot is near (docs/PRD.md 28.5o)."""
        at = _free_at(row, paces.get(row.domain), now, group_paces.get(group(row.domain)))
        if code and row.id not in paged:
            key = group(row.domain)
            if key not in slots:
                slots[key] = groups.plain_slot_in(key)
            if slots[key] > 0:
                at = max(at, now + timedelta(seconds=slots[key]))
        return at

    for n, row in enumerate(rows, 1):
        if n % YIELD_EVERY == 0:
            await asyncio.sleep(0)  # the loop is given back every few milliseconds of this one
        if by_day and board_posting_read(row):
            continue  # the site's own browser is opened in ticked hours only
        if closed is not None and waits_for_sign_in(row, closed, settings):
            continue  # the board's own browser is signed out and the item has no public way: it waits, not leased
        if mine and not taken_any_hour(row, maps_open, window_open, boards_open, follow_open) or (
                reading and held_for_feed(row)):
            continue
        behind_busy = group(row.domain) in busy_groups  # waits behind a worker's leased item: not handed out now
        if not follow_open and follows_up(row):
            continue  # the code-only slice waits for the Follow up grid's hours, with no try used
        if not maps_open and map_held(row, window_open):
            continue  # a map or a recording waits for the grid's hours, with no try used
        if stopped and (host_stops.held(host_stops.item_key(row), stopped) or group(row.domain) in stopped):
            # stopped, or its job system's group is resting (`host_stops.record_fetch_rest`); except a description read
            # of a job system that is read on its page while its feed rests (`rested_page`, the owner, 2026-11-28)
            if not (code and rested_page.instead(row.link, row.kind, (
                    paces[k].stopped_for for k in stopped if k in paces and (
                        host_stops.held(host_stops.item_key(row), {k}) or k == group(row.domain))))):
                continue
            paged.add(row.id)  # read on its page while the feed rests: the plain pace is not its wait
        if unavailable and registry.current().refusal(row.domain):
            continue
        if row.code_only and not code:
            continue  # followup needed is sourced by code only (the owner, 2026-11-13): never a session's
        if not code and refused and (registry.own_browser(row.domain) or registry.own_browser(row.link)):
            continue  # a session works in the page browser, which never loads a board only its own browser reads
        owns = code_owns(row)
        if owns and not code:
            continue  # a job system's posting that code reads is never a session's (PRD 28.5c)
        waits = row.code_only or owns or _code_waits(row)
        if not code and not pace.in_scope(row.domain, scope):
            continue  # held: a session takes nothing outside the scope; the app's own code still tries it
        if (code and not waits) or (not code and waits and owner in pace._code_on):
            continue
        if behind_busy:
            kept_held.append(row)  # still ready for `set_ready`: a leased item is off the queue for seconds before it
            continue  # takes the group lease, and a board turn must not take it in that gap (docs/PRD.md 28.5k)
        (kept_held if (group(row.domain) in held or group_key(row) in held) else kept).append(row)
    # the work of a challenger goes by its number (`challengers`), asked once for the roles of what can be handed out
    if numbers is None:
        numbers = await numbers_of(session, owner, kept, settings.second_impression_size)
    if matches is None:
        matches = await matches_of(session, owner, kept)
    keyed = []
    for n, row in enumerate(kept, 1):  # only what can be handed out is put in order
        role = getattr(row, "role_id", None)
        keyed.append((_order(row, night_key, numbers.get(role) if role is not None else None,
                             matches.get(role) if role is not None else None), row))
        if n % YIELD_EVERY == 0:
            await asyncio.sleep(0)
    keyed.sort(key=lambda pair: pair[0])  # stable, as `sorted(kept, key=_order)` was
    out = []
    for n, (_, row) in enumerate(keyed, 1):
        at = free_at(row)
        if at - now <= WAIT_UP_TO:
            out.append((row, at))
        if n % YIELD_EVERY == 0:
            await asyncio.sleep(0)
    if report:
        ready = Counter(group(row.domain) for row, _ in out)
        for row in kept_held:
            if free_at(row) - now <= WAIT_UP_TO:
                ready[group(row.domain)] += 1
        groups.set_ready(f"{taker.worker}:{'code' if code else 'session'}", dict(ready))
    return out


@dataclass(frozen=True)
class Backlog:
    """How many items wait for a worker, and since when the oldest could have been taken (None: none wait)."""

    count: int
    since: datetime | None


async def backlog(session: AsyncSession, owner: str, worker: str, now: datetime) -> Backlog:
    """How many waiting items of this kind of worker a session could be handed now, and since when the oldest could
    have been: ready, not held by the install's scope, and, outside the ticked hours of the Read in your browser grid,
    one the owner waits on or asked for, or a map in a ticked hour (`_owners_only`, `_maps_open`). The rest, the backlog
    (a scan, a role's sourcing or reading the app queued by itself), is handed out only in a ticked hour or when the
    owner started the kind, so work waiting for the next ticked hour is not work that waits for a worker, and a scan
    ready since the afternoon has waited for one only since the block began (`_scheduled_open_since`). Otherwise
    "Stalled: nothing handed back" would show between blocks with only the block's scans ready. While the pool is held
    (peak hours, a usage limit, a pause, a drain) no session starts, so nothing is takeable (as in `queue.open_work`),
    and work the hold kept waiting has waited for a worker only since it lifted (`availability.counts_from`).
    Otherwise a site added in the morning would read "Stalled" at peak, as would a starred role's item. A domain
    stopped until a time that has not come (a stop that ends, PRD 48.14 d) leaves its items waiting for it, so they
    are no stall either. Unlike `ask`, it ignores claims, busy domains and cooling: it asks what waits for a worker,
    not what could be leased this moment."""
    if await availability.standing(session, owner, availability.Question.POOL):
        return Backlog(0, None)
    base = [BrowserItem.owner == owner, BrowserItem.state == WAITING, BrowserItem.kind.in_(list(WORK[worker])),
            BrowserItem.next_at <= now, _unheld(await pace.scope_of(session, owner)),
            BrowserItem.code_only.is_(False)]
    if registry.own_browser_hosts() and not night.in_ticked(
            (await profile_store.current(session, owner)).settings, MISSION, now):
        base.append(not_(board_posting_reads()))  # held for the ticked hours, not for a worker
    settings = (await profile_store.current(session, owner)).settings
    if (closed := board_unusable()) is not None and (hosts := registry.own_browser_hosts()):
        # items only the board's own browser can read, while it is unusable, wait for the owner's sign-in, not a worker
        kinds = [k for k in (SOURCE, READ, LISTING) if not closed.public_path(k, settings)]
        base.append(not_(and_(BrowserItem.kind.in_(kinds), BrowserItem.domain.in_(
            tuple(dict.fromkeys(host_stops.domain_of(h) for h in hosts))))))
    if await feed_held(session, owner, now):  # held for the read of a followed board's search, not for a worker
        base.append(not_(_held_for_feed_items()))
    if until_the_night := await host_stops.waiting_out(session, owner, now):  # a stop that ends: the items wait for it
        base.append(BrowserItem.domain.not_in(until_the_night))
        if waiting := await host_stops.waiting_ids(session, owner, until_the_night):  # matched on the item's own key
            base.append(BrowserItem.id.not_in(waiting))
    maps_open = await _maps_open(session, owner, worker, now)
    window_open = maps_open or await _window_open(session, owner, worker, now)
    boards_open = await _boards_open(session, owner, worker, now)
    owners = taken_any_hours(maps_open, window_open, boards_open)
    if not maps_open:
        base.append(not_(maps_held(window_open)))  # a map waiting for the grid's hours waits for that, not for a worker
    buckets: list[tuple[ColumnElement[bool], datetime | None]] = [(owners, None)]
    if not await _owners_only(session, owner, worker, now):
        buckets.append((not_(owners), await _scheduled_open_since(session, owner, worker, now)))
    lifted = await availability.counts_from(session, owner, now=now)
    count, since = 0, []
    for condition, opened in buckets:
        n, first = (await session.execute(select(func.count(BrowserItem.id), func.min(BrowserItem.next_at)).where(
            *base, condition))).one()
        count += int(n or 0)
        if (ready := aware(first)) is not None:
            since.append(max([ready, *(t for t in (opened, lifted) if t is not None)]))
    return Backlog(count, min(since, default=None))
