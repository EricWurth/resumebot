"""The browser queue's constants, its in-process state and the pace per domain (see `browser/items.py` for the whole
account of the browser's work)."""

import asyncio
import logging
import random
import re
import uuid
from collections.abc import Collection
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.agents import roster
from app.errors import Busy
from app.jobsearch import as_read, posting_link
from app.jobsearch.browser import reader as br
from app.jobsearch.fetch import groups, host_stops, natural
from app.jobsearch.models import BrowserDomain, BrowserItem
from app.jobsearch.profile import store as profile_store
from app.jobsearch.states import BrowserKind, BrowserState
from app.jobsearch.work.door import caller
from app.sites import added, registry

log = logging.getLogger(__name__)

SOURCE, READ, SCAN, MAP, RECORD, LISTING = (k.value for k in BrowserKind)
WAITING, LEASED, DONE, STUCK, DROPPED = (s.value for s in BrowserState)
#: The two kinds of worker (the pool's agent kinds) and the items each takes, in the order it takes them.
WORKER, PATHFINDER = roster.BROWSER_READER, roster.PATHFINDER
WORK = {WORKER: (SOURCE, READ, SCAN), PATHFINDER: (MAP,)}
#: A session works one track: role work (`source`, `read`), site reading (`scan`) or mapping. Site reading never
#: crowds out role work in one session.
TRACK = {SOURCE: "roles", READ: "roles", SCAN: "sites", MAP: "map", RECORD: "record", LISTING: "roles"}
RANK = {SOURCE: 0, READ: 1, SCAN: 2, MAP: 0, RECORD: 0, LISTING: 0}

#: What a worker may hand back for each kind of item.
FOUND, EASY_APPLY, NOT_FOUND, GONE, BLOCKED = "found", "easy_apply", "not_found", "gone", "blocked"
TEXT, UNREADABLE = "text", "unreadable"
FINISHED, FAILED = "done", "failed"
RESULTS = {SOURCE: (FOUND, EASY_APPLY, NOT_FOUND, GONE, BLOCKED), READ: (TEXT, GONE, UNREADABLE, BLOCKED),
           SCAN: (FINISHED, BLOCKED, FAILED), MAP: (FINISHED, BLOCKED, FAILED),
           RECORD: (FINISHED, BLOCKED, FAILED), LISTING: (TEXT, GONE, UNREADABLE, BLOCKED)}
#: What an attempt says when nothing was handed back (the lease ran out, the session ended or was paused).
NO_RESULT = "no_result"

#: The `priority` of a source or listing item for a role in Followup needed (2026-11-03): in `takeable._order` it goes
#: behind the owner's asks and the challengers, the starred (0) and the roles on deck, and behind the priority-1
#: reads and scans, so a backlog of hundreds never holds them back. The reads of Followup roles stay priority 1
#: (`queue._wanted`).
#: Inside a job system's group, though, every such item goes before a new board's turn (the owner, 2026-12-03: the card
#: further right goes first, leads already held before new reads): `groups.set_ready` / `groups.ready_for`.
BACKLOG = 2
#: The `priority` of what the owner added (a job by its link, and the sourcing and reading of the role it made): first
#: in the next ticked hour, ahead of the owner's own asks (0), but not taken at any hour (`takeable.owners_item` is
#: priority 0 alone). The owner, 2026-11-23: "A job i add should wait unless its urgent. if it is i'll just tell you"
#: (PRD 52.9); Run now or Wake up on the kind (`pool.owner_running`) and the door's `browser.try_item` still take it
#: at once.
ADDED = -1

#: How long a lease lasts without a call from the session that holds it.
LEASE = timedelta(minutes=10)

#: How long a session may work one item, by kind (the owner, 2026-10-16: a box per item; the owner, 2026-10-19: and a
#: cap of items per session, `Settings.browser_items_per_session`). An
#: item that runs past its box is handed back for its worker as timed out (`not_found` for a source, `unreadable` for a
#: read, tried again like any other), and a scan ends as it stands. A map has none: it takes as long as a site needs.
#: The boxes are the owner's, on Agent Settings (`Settings.source_item_minutes`, `read_item_minutes`,
#: `scan_item_minutes`).
def timebox(s, kind: str, link: object = None) -> timedelta | None:
    """How long a session may work an item of `kind`, by the profile's Settings `s`; None for a kind with no box. A read
    whose `link` is a saved search on a careers home has the scan item's box (the owner, 2026-12-06: "give them up to 15
    minutes. when they are done they can be done."): it searches and pages through a board's results, and the box is a
    ceiling, not a wait: the worker hands back as soon as it is done."""
    if kind == READ and posting_link.search_state(link) is not None:
        kind = SCAN
    minutes = {SOURCE: s.source_item_minutes, READ: s.read_item_minutes, SCAN: s.scan_item_minutes}.get(kind)
    return None if minutes is None else timedelta(minutes=minutes)


TIMED_OUT = "timed out"


def follow_domains() -> tuple[str, ...]:
    """The domains of the boards whose roles must be followed to the employer's own site (a runbook's
    `follow_to_employer`), as registrable domains. The queue holds their page loads for the one reader that keeps its
    own clock there (`takeable`'s hold). The added sites whose learned runbook follows each role to the employer's own
    site join them (`sites.added.follow_domains`, the engine's in-memory overlay: no database, no network)."""
    return tuple(dict.fromkeys((
        *(host_stops.domain_of(h) for r in registry.current().runbooks
          if r.kind == "board" and r.follow_to_employer for h in r.hosts),
        *added.follow_domains())))


def site_name(domain: str | None) -> str:
    """What the site on this domain is called, by its runbook; the domain itself when none names it."""
    runbook = registry.for_host(domain)
    return runbook.name if runbook else (domain or "the site")


def code_source_domains() -> tuple[str, ...]:
    """The boards whose `source` items the app's code tries first, over the app's browser (their Apply link's address):
    the followed boards, and the boards whose posting page the code reads as well (a runbook's
    `code_reads_postings`)."""
    return tuple(dict.fromkeys((*follow_domains(), *(host_stops.domain_of(h) for h in registry.code_read_hosts()))))


def reads_postings(domain: str | None) -> bool:
    """Whether the app's code reads the postings of this domain's board (a runbook's `code_reads_postings`)."""
    return bool(domain) and domain in {host_stops.domain_of(h) for h in registry.code_read_hosts()}


#: A short, random gap (5 to 12 seconds, the owner, 2026-10-16) is what `page_gap` still gives for the places that only
#: reserve a gap after a hand-back or a lease; a domain whose pages are read at a slower pace (its runbook's
#: `pace_seconds`) is held to that one. The pages themselves keep the natural pace (`natural_gap`).
PAGE_GAP = (5.0, 12.0)
#: How long a domain rests after a rate-limit page (a refusal or bot check is a stop instead, `host_stops.py`: for good,
#: and for a site whose runbook says so until the first ticked hour after a day, PRD 48.14 d): an
#: hour, then eight hours if it is limited again before a success.
COOLING = (timedelta(hours=1), timedelta(hours=8))
#: A `not_found`, `unreadable` or failed map waits the owner's `unreadable_retry_hours` before the next try, and after
#: their `unreadable_tries` such tries a role's item is stuck (Missions, Read in the browser).

#: An item whose domain is free within this long is waited for (the worker is told to wait), not given up on.
WAIT_UP_TO = timedelta(seconds=15)

#: How long a note may be, and the most items a run's line keeps.
NOTE_MIN, NOTE_MAX, RUN_ITEMS = 3, 300, 500

#: What an item's note starts with when its page could not be loaded at all (a load that timed out, a network-level load
#: error): it counts like a site that is down (the owner, 2026-12-08: "yes count it like a site that's down"), so it
#: uses no try, closes no role and waits for a later day (`handback.hand_back`). It names no tab and no browser that
#: "would not" do anything, which the hand-back would read as a tab that never opened, and it says the site is down so
#: `host_stops.is_site_down` reads it as one (its one light ping, the three hosts in a row).
NO_LOAD_NOTE = "the page could not be loaded at all (counted as the site being down)"

#: What the page browser says when a page could not be loaded at all: the load's own time out, or the network's.
_NO_LOAD = re.compile(
    r"Timeout \d+\s*ms exceeded|ERR_(?:CONNECTION_(?:RESET|REFUSED|CLOSED|ABORTED|TIMED_OUT|FAILED)|TIMED_OUT|"
    r"EMPTY_RESPONSE|ADDRESS_UNREACHABLE|INTERNET_DISCONNECTED)|"
    r"NS_ERROR_(?:NET_(?:RESET|TIMEOUT|INTERRUPT)|CONNECTION_REFUSED|OFFLINE)|"
    r"connection (?:was )?(?:closed|refused|reset)|timed out", re.I)
#: What it says when the trouble is the tab, the browser or the tunnel, never the page: left to their own handling.
#: Matched on the error's first line with addresses and quoted text taken out, so a posting's address never counts.
_NOT_THE_PAGE = re.compile(
    r"crashed|(?:has|had|was) been closed|was closed|invalid url|about:|NS_ERROR_PROXY|PROXY_", re.I)
_ADDRESS = re.compile(r"https?://\S+|\"[^\"]*\"")


def unloadable_text(detail: str) -> bool:
    """Whether the browser's words for a failed load say the page could not be loaded at all (a load that timed out, a
    reset, refused or closed connection), and not that its tab crashed, the browser was closed, the address was
    invalid or the tunnel's proxy failed (those keep their own handling). A name that did not resolve is a dead
    domain and stays a counted page fault. Only the first line is read, less any address."""
    lines = (detail or "").strip().splitlines()
    text = _ADDRESS.sub(" ", lines[0]) if lines else ""
    return bool(_NO_LOAD.search(text)) and not _NOT_THE_PAGE.search(text)

#: The owners whose code-first worker runs (`browser_code.code_loop`): only then does a session wait for code to try an
#: item first. Without it (a test, an app started without its schedule) sessions take every item, as before.
_code_on: set[str] = set()


class BrowserWorkError(br.BrowserError):
    """The door refuses, in plain words."""


def gap() -> timedelta:
    """The wait before the next page on a domain: a different number of seconds each time, within `PAGE_GAP`."""
    return timedelta(seconds=random.uniform(*PAGE_GAP))


def page_gap(domain: str | None) -> timedelta:
    """The wait before the next page on `domain`: `gap()`, and never less than the pace a host of that domain is read
    at (its runbook's `pace_seconds`: a board's public pages, one every 30 seconds, PRD 48.4 and 48.13), whoever loads
    the page. The sessions, the digest and the app's own code all keep the domain's one pace."""
    every = added.floor_for_domain(domain)
    return max(gap(), timedelta(seconds=every))


def natural_gap(pace: BrowserDomain, domain: str | None, rng: random.Random | None = None) -> timedelta:
    """The wait after a page on `domain` (the owner, 2026-11-20: the natural pace is every site's default): a gap or,
    after a few pages, a break (`fetch/natural.py`), never less than the pace the domain's runbook holds it to. The
    domain's state (`pages_since_break`, `break_after`) is advanced on `pace`; the caller flushes."""
    seconds, state = natural.next_gap(natural.State(pace.pages_since_break or 0, pace.break_after or 0),
                                      rng or random,  # type: ignore[arg-type]
                                      registry.natural_for(domain))  # the owning runbook's own natural pace
    pace.pages_since_break, pace.break_after = state.pages, state.break_after
    return timedelta(seconds=max(seconds, added.floor_for_domain(domain)))


def worker_of(session_id: str | None) -> str:
    """The kind of worker a session is, by its id (the runner names it `<kind>-<hex>`)."""
    return PATHFINDER if (session_id or "").split("-", 1)[0] == PATHFINDER else WORKER


#: The id prefix of the app's own code-first workers (`browser/code.py`): no Claude session, no run of their own.
CODE = "code"


def is_code(session_id: str | None) -> bool:
    return (session_id or "").split("-", 1)[0] == CODE


#: The code-first workers that are in a turn now (`browser/code.py` `code_once`, by worker id): a lease one of them
#: holds is alive. A lease of a worker that is in no turn is heard from nobody (`leases.expire` gives it back).
_code_turns: dict[str, int] = {}


#: What a session still owes the site's pace after the door answered a call before its wait was over (`browser/mcp.py`):
#: the heartbeat's under the session id, a page digest's under `digest:<sid>:<url>`; the moment its page may load. Kept
#: here, not in the door, so every way an item ends can clear it (`forget_owed`).
_owed: dict[str, datetime] = {}


def forget_owed(sid: str | None) -> None:
    """The session's item ended (handed back, returned, its lease ran out or was given back, timed out): what its pace
    still owed is no one's now, so the next item reserves its own turn. A stale owed time, long past, let a later digest
    of the same address load at once with no turn reserved (found in the 2.57.3 release review)."""
    if not sid:
        return
    for key in [k for k in _owed if k == sid or k.startswith(f"digest:{sid}:")]:
        del _owed[key]


def code_turn(sid: str, on: bool) -> None:
    """A code-first worker begins (or ends) a turn."""
    left = _code_turns.get(sid, 0) + (1 if on else -1)
    if left > 0:
        _code_turns[sid] = left
    else:
        _code_turns.pop(sid, None)


def code_in_turn(sid: str | None) -> bool:
    """Whether the code-first worker `sid` is in a turn of this program now."""
    return bool(sid) and _code_turns.get(sid or "", 0) > 0


def code_is_running(owner: str) -> bool:
    """Whether the code-first workers of this owner run in this program (`code_running`)."""
    return owner in _code_on


def code_running(owner: str, on: bool) -> None:
    """The code-first worker started (or stopped) for this owner."""
    if on:
        _code_on.add(owner)
    else:
        _code_on.discard(owner)


#: What a waiting item's last note says while the owner limits the browser to some websites and the item is for another
#: (`mark_held`); cleared when the list is widened.
HELD_PREFIX = "held: browser limited to "


def in_scope(domain: str | None, scope: Collection[str]) -> bool:
    """Whether the browser may work on this domain: the owner's list of websites (`Settings.browser_domains`, Where to
    look; empty: every one), each with its subdomains."""
    host = (domain or "").lower()
    return not scope or any(host == d or host.endswith("." + d) for d in scope)


def held_note(scope: Collection[str]) -> str:
    return HELD_PREFIX + ", ".join(scope)


async def scope_of(session: AsyncSession, owner: str) -> tuple[str, ...]:
    """The owner's list of websites the browser may work on, as the profile in force has it (empty: every one)."""
    return tuple((await profile_store.current(session, owner)).settings.browser_domains)


async def mark_held(session: AsyncSession, owner: str) -> int:
    """Mark the waiting items the scope holds back (`held: browser limited to example.com`) and let go the ones it no
    longer does. They stay waiting, never dropped. Returns how many are held. The caller commits. Only the items whose
    note changes are locked (`as_read.lock`: waiting items only, one another transaction holds, a lease or a hand-back
    under way, is left out), so a pass that changes nothing writes nothing."""
    from app.jobsearch import off_turn

    async with off_turn.reading(session) as looking:  # a pass that changes nothing takes no writer's turn
        scope = await scope_of(looking, owner)
        wanted = [BrowserItem.owner == owner, BrowserItem.state == WAITING]
        if not scope:  # nothing is held back: only an item that still holds the note is let go
            wanted.append(BrowserItem.last_note.startswith(HELD_PREFIX, autoescape=True))
        rows = (await looking.execute(select(BrowserItem.id, BrowserItem.domain, BrowserItem.last_note).where(
            *wanted))).all()
    held = 0
    notes: dict[uuid.UUID, str | None] = {}
    for item_id, domain, note in rows:
        if not in_scope(domain, scope):
            held += 1
            if note != held_note(scope):
                notes[item_id] = held_note(scope)
        elif (note or "").startswith(HELD_PREFIX):
            notes[item_id] = None
    locked = await as_read.lock(session, BrowserItem, list(notes), where=(BrowserItem.state == WAITING,))
    for row in locked.rows.values():
        row.last_note = notes[row.id]
    await session.flush()
    return held


def _asker() -> str:
    sid = caller.get().session_id
    if not sid:
        raise BrowserWorkError("this call names no session (the runner sends X-Session-Id): stop")
    return sid


def _ago(age: timedelta) -> str:
    minutes = max(int(age.total_seconds() // 60), 0)
    if minutes < 60:
        return f"{max(minutes, 1)} minute{'s' if minutes != 1 else ''}"
    if minutes < 48 * 60:
        return f"{minutes // 60} hour{'s' if minutes // 60 != 1 else ''}"
    return f"{minutes // 1440} days"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


#: The in-app turn for the mission's row, one per owner: (the loop it belongs to, its lock). See `lock_mission`.
_mission_turns: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Lock]] = {}
#: Set on a session whose transaction holds the owner's turn (the session's `info`).
_TURN_HELD = "browser_mission_turn"


def _mission_turn(owner: str) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    held = _mission_turns.get(owner)
    if held is None or held[0] is not loop:  # a new loop (a test's) begins with a free turn
        held = _mission_turns[owner] = (loop, asyncio.Lock())
    return held[1]


async def lock_mission(session: AsyncSession, owner: str) -> None:
    """Take the owner's turn on the "Read in your browser" queue: the first thing a call does that hands out items or
    inserts a session's run, so every call takes it in the same place. There is no row to lock in the database (it has
    one writer): the turn is the app's own, an in-process lock per owner (`_mission_turn`).

    Waited for `lock_timeout` at most: past that it raises `Busy`, and the call says to wait (a hand-out), takes nothing
    (the code-first worker) or is refused to be made again (a hand-back), so no call queues behind a long one.

    The wait is made in the app before the call has a pooled connection: waiting inside the database held one
    connection for each waiting call, and about ten of them (the sessions and the code-first workers) were all the pool
    had, so the night's read could not save a board. The turn is let go when the session's transaction ends. One call
    per transaction: a second call in the same transaction already holds it."""
    why = "the browser's queue is busy for a moment; nothing was changed"
    if session.info.get(_TURN_HELD):
        return
    turn = _mission_turn(owner)
    wait = (db.BACKGROUND_LOCK_TIMEOUT_MS if db.in_background() else db.LOCK_TIMEOUT_MS) / 1000
    try:
        async with asyncio.timeout(wait):
            await turn.acquire()
    except TimeoutError:
        raise Busy(why) from None
    session.info[_TURN_HELD] = True

    def let_go(_session, transaction) -> None:
        # Left listening once it has let go (removing it during the event's own dispatch fails); it does nothing then.
        if transaction.parent is None and session.info.pop(_TURN_HELD, None):
            turn.release()

    event.listen(session.sync_session, "after_transaction_end", let_go)


async def _pace(session: AsyncSession, owner: str, domain: str) -> BrowserDomain:
    row = await session.scalar(select(BrowserDomain).where(
        BrowserDomain.owner == owner, BrowserDomain.domain == domain))
    if row is None:
        row = BrowserDomain(owner=owner, domain=domain, blocks=0)
        session.add(row)
        await session.flush()
    return row


async def group_pace(session: AsyncSession, owner: str, domain: str) -> Any:
    """The pace of the read group of this domain (`fetch/groups.py`: a job system's sites share one, any other
    domain has
    its own): its next page and the natural pace's counts."""
    return await groups.group_row(session, owner, groups.group_of_host(domain))


async def note_page_read(session: AsyncSession, owner: str, domain: str, how: str, now: datetime) -> None:
    """Record what the app's own read of this domain saw (`BrowserDomain.page_read`: `robots`,
    `sites/robots_refused.py`). The caller commits."""
    pace = await _pace(session, owner, domain)
    pace.page_read, pace.page_read_at = how, now


async def whole(session: AsyncSession, row: Any) -> BrowserItem:
    """The item with every column loaded, from the id of a row `takeable.ask` returned: the caller leases it or
    offers it, and reads and writes the rest of it. Read again in place if the session holds it already."""
    got = await session.get(BrowserItem, row.id, populate_existing=True)
    assert got is not None, f"item {row.id} is gone"
    return got
