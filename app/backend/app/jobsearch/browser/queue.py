"""Making the browser's queue from the roles and sites, and what the owner sees of it: what each session is on, the
health line, the stall (see `browser/items.py`)."""

import asyncio
import logging
import re
import time
import uuid
from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.dialects.sqlite import insert as lite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import db, night_log
from app.inbox import service as inbox
from app.jobsearch import as_read, off_turn, stages
from app.jobsearch.browser import go_checks, takeable
from app.jobsearch.browser import leases as browser_leases
from app.jobsearch.browser import pace as browser_pace
from app.jobsearch.browser import reader as br
from app.jobsearch.browser.pace import (
    ADDED,
    BACKLOG,
    CODE,
    DONE,
    DROPPED,
    LEASE,
    LEASED,
    LISTING,
    MAP,
    NO_RESULT,
    PATHFINDER,
    READ,
    RECORD,
    SCAN,
    SOURCE,
    STUCK,
    WAITING,
    WORK,
)
from app.jobsearch.browser.takeable import Taker
from app.jobsearch.fetch import host_stops
from app.jobsearch.models import (
    ORIGIN_OWNER,
    OWN_ORIGINS,
    BrowserAttempt,
    BrowserDomain,
    BrowserItem,
    Opportunity,
    read_first,
)
from app.jobsearch.postings import chase, noise
from app.jobsearch.postings import sourced as sourcing
from app.jobsearch.postings.chase import YIELD_EVERY
from app.jobsearch.profile import schema as profile_schema
from app.jobsearch.profile import store as profile_store
from app.jobsearch.work import availability, queue
from app.jobsearch.work import hours as night
from app.models.agent import AgentKindPause
from app.models.work import TASK_DONE, TASK_OPEN
from app.sites import registry, where
from app.sites.models import Site
from app.timeutil import aware

log = logging.getLogger(__name__)


#: A site is scanned again this long after its last scan: the owner's `Settings.scan_again_hours` (Where to look). A
#: plan reads it from the profile with the rest and keeps it here, for the work queue's hook (`scan_every`, called by
#: `work/queue/watch._scan_again`), which is no async code and reads no database. Until a plan has read the profile
#: it is the setting's default, defined once in the schema.
_scan_every = timedelta(hours=profile_schema.SCAN_AGAIN_HOURS)


def scan_every() -> timedelta:
    """How long after its last scan a site is scanned again, as the last plan read it from the owner's settings."""
    return _scan_every

#: A stall: work waits and nothing has been handed back for this long. Told to the owner when it lasts `STALL_TELLS`.
STALL, STALL_TELLS = timedelta(minutes=30), timedelta(hours=2)
STALL_KEY = "browser-stall"

#: What the strip and the health line call each kind.
LABELS = {SOURCE: "source", READ: "read", SCAN: "scan", MAP: "map", RECORD: "record", LISTING: "listing"}

_stall_logged: dict[tuple[str, str], datetime] = {}


def _spec(**fields) -> dict:
    return {"role_id": None, "posting_id": None, "site": None, "priority": 1, "order_at": None, "code_only": False,
            **fields}


async def _wanted(session: AsyncSession, owner: str, sites: dict[str, list[Site]], *, now: datetime | None = None,
                  aging: set[uuid.UUID] | None = None) -> dict[tuple[str, str], dict]:
    """Every piece of browser work the roles and sites call for now, by (kind, target). A Followup needed role that
    would be over the freshness limit before the queue reaches it has no item (`_unreachable`); `aging`, when given, is
    filled with those roles' ids."""
    out: dict[tuple[str, str], dict] = {}
    # Gates first: a role in Fact checking is judged on what its listing shows
    # before a browser item is queued for it, so a role a cheap gate stops (it is gated out) is never opened. The
    # reading is the pipeline's turn's (`schedule.read_gate_facts`, every 30 seconds), in short transactions of
    # its own, never here: the hand-out's transaction holds the browser mission's row lock (`next_item`, `code_take`),
    # and a long read inside it would queue every other hand-out behind it, each holding a connection.
    await sourcing.source_held(session, owner)  # a role that holds its employer's link needs no session to find it
    await br.note_no_link(session, owner)
    if await db.release_if_free(session):  # what those two wrote is whole: the reads below hold no role
        # ... and write nothing, so they are a reader's: no turn is held while they read every role, site and item.
        # Where the transaction cannot be released, they stay in it.
        await db.read_only(session)
    held = chase.HeldOnce()  # the postings' dates, read once for every list below that asks the age of a role
    board = await br.board_roles(session, owner, sites, held=held)
    for r in board:
        # A starred role's sourcing is handed out before every other (`priority` 0, the newest `order_at`); a role in
        # Followup needed is the backlog, after everything else (`BACKLOG`, `takeable._order`).
        # The stamp is the time the item is made or opened again, not a fact to keep current (`stamped`, `_plan`).
        first = ({"priority": 0, "order_at": datetime.now(UTC), "stamped": True} if r.get("first")
                 else {"order_at": r.get("order_at")})
        if r.get("backlog"):
            first["priority"] = BACKLOG
        # Followup needed is sourced by code only (the owner, 2026-11-13): no session is handed the item, and what code
        # cannot get is closed as noise (`postings/noise.py`). Never for a role of the owner's own data.
        first["code_only"] = bool(r.get("backlog")) and r.get("origin") not in OWN_ORIGINS
        out[(SOURCE, r["role_id"])] = _spec(role_id=uuid.UUID(r["role_id"]), site=r["site"], link=r["link"],
                                            domain=br.domain(r["link"]), **first)
    # A followed board's role in Followup needed has its page read by the app's own code (the owner, 2026-11-05,
    # docs/PRD.md 48.14): its text takes the role out of Followup needed, and the employer's posting is looked for at
    # the read-next mark (`models.SOURCE_NEXT`). The backlog: after everything else, in the ticked hours, the youngest
    # role first. The page of a role the owner is in talks about, whose employer's text is out of reach, is the
    # owner's own (priority 0, any hour: the board-copy module of `postings/`, `reader.listing_roles` says which);
    # every other page is the backlog.
    for r in await br.listing_roles(session, owner, held=held):
        first = {"priority": 0, "order_at": datetime.now(UTC), "stamped": True} if r.get("first") else {
            "priority": BACKLOG, "order_at": r["order_at"]}
        # a role in Followup needed is never handed to a session (PRD 32.6): its page is code's alone
        first["code_only"] = bool(r.get("backlog")) and r.get("origin") not in OWN_ORIGINS
        out[(LISTING, r["role_id"])] = _spec(role_id=uuid.UUID(r["role_id"]), posting_id=uuid.UUID(r["posting_id"]),
                                             link=r["link"], domain=br.domain(r["link"]), **first)
    added = await br.to_read_added(session, owner, -1)
    in_full = await br.to_read_in_full(session, owner, sites, -1, skip=[r["role_id"] for r in board])
    at_source = await br.to_read_at_source(session, owner, -1, skip=[r["role_id"] for r in added + in_full])
    for r in added:
        out[(READ, r["role_id"])] = _spec(posting_id=uuid.UUID(r["role_id"]), link=r["link"],
                                          domain=br.domain(r["link"]), priority=ADDED, order_at=r.get("order_at"))
    for r in in_full + at_source:
        # a role in Followup needed is read by code only, as its source is (PRD 32.6; found 2026-11-30: code passed such
        # a read on and a session was free to take it); the owner's own data keeps its fallback
        out[(READ, r["role_id"])] = _spec(role_id=uuid.UUID(r["role_id"]), link=r["link"], domain=br.domain(r["link"]),
                                          order_at=r.get("order_at"),
                                          code_only=bool(r.get("backlog")) and r.get("origin") not in OWN_ORIGINS)
    # A challenger (docs/PRD.md 24.15b) with a step missing has an item for it, whatever the app gave up on: the role
    # the browser or the analyst gave up on is tried again once a night, in the order of its number (`takeable._order`).
    # Found when three Sourced roles in "waiting for the posting's text" had no read item at all.
    challenging = await takeable.challengers(
        session, owner, (await profile_store.current(session, owner)).settings.second_impression_size)
    have = {key[1] for key in out if key[0] in (SOURCE, READ, LISTING)}
    if lacking := {str(i) for i in challenging} - have:
        for r in await br.to_read_at_source(session, owner, -1, skip=have, given_up=True):
            if r["role_id"] in lacking:
                out[(READ, r["role_id"])] = _spec(role_id=uuid.UUID(r["role_id"]), link=r["link"],
                                                  domain=br.domain(r["link"]), order_at=r.get("order_at"))
    for role_id, link in await go_checks.browser_checks(session, owner):  # Go's check that a posting is still open
        out[(READ, str(role_id))] = _spec(role_id=role_id, link=link, domain=br.domain(link), priority=0)
    from app.jobsearch.browser.recipes import (
        record as recipe_record,  # it reads the browser code, which reads this module
    )

    for ask in await recipe_record.wanted(session, owner):  # a recording the owner or a broken recipe asked for
        out[(RECORD, ask["site"])] = _spec(site=ask["site"], link=ask["link"], domain=ask["domain"],
                                           priority=ask["priority"])
    # A role the owner asked for is theirs, not the backlog: one they starred or moved to Ready to Launch before it was
    # read (`read_first`: its sourcing is already first, its reading is too now), or asked to have researched. Its
    # sourcing and its reading are handed out at any hour (`priority` 0, `takeable.owners_item`). So is a role the
    # owner is in talks about (the owner, 2026-11-05, `postings/unbuilt.py`: it needs no ask), and one the owner applied
    # to is the backlog, after everything else (`BACKLOG`).
    from app.jobsearch.research import line  # it reads the browser code, which reads this module

    # A role the owner's link made or adopted (`origin` owner, asked for by `add_link`/`from_posting`) is theirs but
    # added, not urgent: it waits for the next ticked hour and goes first in it (`ADDED`, the owner, 2026-11-23: "A
    # job i add should wait unless its urgent"). A star, a move to Ready to Launch and Active Discussion stay at any
    # hour.
    asked = set((await session.scalars(select(Opportunity.id).where(
        Opportunity.owner == owner,
        or_(read_first(), and_(line.owners_asks(), Opportunity.origin != ORIGIN_OWNER),
            Opportunity.status == stages.ACTIVE_DISCUSSION)))).all())
    added_roles = set((await session.scalars(select(Opportunity.id).where(
        Opportunity.owner == owner, line.owners_asks(), Opportunity.origin == ORIGIN_OWNER))).all()) - asked
    applied = set((await session.scalars(select(Opportunity.id).where(
        Opportunity.owner == owner, Opportunity.status == stages.APPLIED))).all())
    for (kind, _), spec in out.items():
        if kind in (SOURCE, READ) and spec["role_id"] in asked:
            spec["priority"] = 0
            spec["code_only"] = False
        elif kind in (SOURCE, READ) and spec["role_id"] in added_roles:
            spec["priority"] = ADDED
            spec["code_only"] = False
        elif kind in (SOURCE, READ) and spec["role_id"] in applied:
            spec["priority"] = BACKLOG
            spec["code_only"] = False
    for role_id in await _unreachable(session, owner, out, now or datetime.now(UTC), held):
        if aging is not None:
            aging.add(role_id)
        for key in [k for k, spec in out.items() if k[0] in CHASED and spec["role_id"] == role_id]:
            del out[key]
    learning = await br.to_learn(session, owner, sites)
    for host, rows in sites.items():
        # No map or scan of a board only its own browser reads.
        if registry.own_browser(host):
            continue
        can_map = can_scan = True
        start = br.recorded_portal(rows) or rows[0].url
        if can_map and host in learning:
            # A site the owner added is mapped first and outside the daily budget (`priority` 0), in a ticked hour
            # like the app's own (`takeable.map_held`: the owner, 2026-11-23, "it waits until midnight").
            added = any(r.added_by == "owner" for r in rows)
            out[(MAP, host)] = _spec(site=host, link=rows[0].url, domain=br.domain(host),
                                     order_at=rows[0].learn_tried_at, priority=0 if added else 1)
        if can_scan and await br.browser_recipe(session, rows[0]) is not None:
            out[(SCAN, host)] = _spec(site=host, link=start, domain=br.domain(start))
    if out and takeable.board_unusable() is not None:  # nothing waits for the board's sign-in (PRD 48.20, 2026-11-27)
        out = takeable.without_sign_in_waits(out, (await profile_store.current(session, owner)).settings)
    return {key: spec for key, spec in out.items() if spec["domain"]}


#: The kinds of item a Followup needed role's chase makes.
CHASED = (SOURCE, READ, LISTING)


async def _unreachable(session: AsyncSession, owner: str, out: dict[tuple[str, str], dict], now: datetime,
                       held: chase.HeldOnce) -> set[uuid.UUID]:
    """The Followup needed roles whose code-only items (the chase: source, read, listing) the queue would reach too
    late (`chase.unreachable`): the items ahead of one are the code-only items of its read group that
    `takeable._order` puts before it, and the rate is what the group settled in the last days. Roles the owner asked for
    or applied to are no code-only item (above), so never here."""
    from app.jobsearch.fetch import groups

    # An item that is stuck takes no turn in the queue (nothing is handed it until a refresh opens it again): it is no
    # item ahead of another, and no role is judged by it.
    stuck = set((await session.execute(select(BrowserItem.kind, BrowserItem.target).where(
        BrowserItem.owner == owner, BrowserItem.state == STUCK, BrowserItem.kind.in_(CHASED)))).all())
    rows = [(key, spec) for key, spec in out.items()
            if key[0] in CHASED and spec["code_only"] and spec["role_id"] is not None and key not in stuck]
    if not rows:
        return set()
    made = [SimpleNamespace(id=spec["role_id"], role_id=spec["role_id"], kind=key[0], priority=spec["priority"],
                            order_at=spec["order_at"], created_at=None) for key, spec in rows]
    matches = await takeable.matches_of(session, owner, made)
    night_key = night.day_of(now).isoformat()
    entries = {}
    for (_key, spec), row in zip(rows, made, strict=True):
        entry = (spec["role_id"], groups.group_of_host(spec["domain"]),
                 takeable._order(row, night_key, None, matches.get(spec["role_id"])))
        entries.setdefault(spec["role_id"], entry)  # a role's items are one turn
    return await chase.unreachable(session, owner, entries.values(), now, held)


#: The facts of a piece of work that a refresh keeps current on its item.
FIELDS = ("role_id", "posting_id", "site", "link", "domain", "priority", "order_at", "code_only")
#: What a plan reads of an item: the key it is found by and its state, and the facts it compares (`FIELDS`), which it
#: compares only for an item that waits, so the others come with none; and when a scan was done (a scan is opened again
#: only `Settings.scan_again_hours` after it). The item's lease, tries and notes are not read, and not loaded: a plan
#: reads every item the queue has ever made (tens of thousands, most of them done or dropped), as plain rows (it
#: writes nothing: `_apply` takes the rows it changes again, locked). Taken a few hundred at a time (`PLAN_FETCH`).
PLAN_ITEM_COLUMNS = (
    BrowserItem.id, BrowserItem.kind, BrowserItem.target, BrowserItem.state,
    BrowserItem.code_only.label("was_code_only"),
    # What says a stuck item was ended by a stop (`handback`, `host_stops.end_waiting`) and which host's it was.
    case((BrowserItem.state == STUCK, BrowserItem.link)).label("stuck_link"),
    case((BrowserItem.state == STUCK, BrowserItem.domain)).label("stuck_domain"),
    case((BrowserItem.kind == SCAN, BrowserItem.done_at)).label("done_at"),
    *(case((BrowserItem.state == WAITING, getattr(BrowserItem, f))).label(f) for f in FIELDS))
PLAN_FETCH = YIELD_EVERY * 2
#: The states of an item that is open: the plan reads these for every item, and the closed ones only by key.
OPEN = (WAITING, STUCK, LEASED)
#: How many items one statement of a refresh adds.
CHUNK = 500


@dataclass
class _Plan:
    """What a refresh found to change, read with nothing locked: the items to add, the waiting items whose facts
    changed (by id, with the columns that did), the done or dropped items to open again, and the waiting or stuck items
    no longer called for. `_apply` takes each row as it is when it writes."""

    adds: list[dict] = field(default_factory=list)
    fills: dict[uuid.UUID, dict] = field(default_factory=dict)
    reopens: dict[uuid.UUID, dict] = field(default_factory=dict)
    #: The stuck items a stop ended whose host has no stop in force now: they are in `reopens` too, and their roles'
    #: note, the stop's words, is cleared with them.
    thaws: set[uuid.UUID] = field(default_factory=set)
    drops: list[uuid.UUID] = field(default_factory=list)
    #: The Followup needed roles left unchased now because they would be over the freshness limit before their turn
    #: (`_unreachable`): they hold `chase.AGING_NOTE`, and a role that holds it and is not here has it taken off.
    aging: set[uuid.UUID] = field(default_factory=set)
    #: The roles that hold `chase.AGING_NOTE` now, read with the plan on a reader: the scan of every role's note is not
    #: made under the writer's turn. `_note_aging`'s updates still test each note as it is when they write.
    holding_aging: set[uuid.UUID] = field(default_factory=set)
    #: This process's CPU seconds by phase of the plan, for the debug line of `refresh`.
    cpu: dict[str, float] = field(default_factory=dict)


async def _plan(session: AsyncSession, owner: str, now: datetime) -> _Plan | None:
    """Read the roles, sites and items and say what would change. Nothing is locked: no hand-out waits behind it. None
    while the owner has paused the mission."""
    # The mission and the sites are read in a reader's session: in the writer's they began the turn here, and it lasted
    # to `source_held`'s release (a loaded drain made it long). Where the caller
    # holds a transaction the reader is the session itself, as it was.
    global _scan_every
    async with off_turn.reading(session) as reader:
        _scan_every = timedelta(hours=(await profile_store.current(reader, owner)).settings.scan_again_hours)
        if not any(await takeable.missions_on(reader, owner)):  # either mission's items are planned; none paused away
            return None
        stopped = {r.domain for r in (await reader.scalars(select(BrowserDomain).where(
            BrowserDomain.owner == owner, BrowserDomain.stopped_at.is_not(None)))).all() if host_stops.in_force(r, now)}
        sites = await br.browser_sites(reader, owner)  # none left: every open item of a site's is dropped below
    plan = _Plan()
    began = time.process_time()
    spent = plan.cpu
    wanted = await _wanted(session, owner, sites, now=now, aging=plan.aging)
    plan.holding_aging = set((await session.scalars(select(Opportunity.id).where(
        Opportunity.owner == owner, Opportunity.browser_note == chase.AGING_NOTE))).all())
    rows = {}
    # The stuck items a stop ended (a refusal is the only way an item ends stuck as blocked): read apart, a few rows, so
    # that the plan's wide read of every item carries no result column.
    # With its words, which end "(at <address>)" when the refusal was met at another address than the item's own
    # (`handback`): a few rows, and the only ones whose note is read.
    blocked = dict((await session.execute(select(BrowserItem.id, BrowserItem.last_note).where(
        BrowserItem.owner == owner, BrowserItem.state == STUCK,
        BrowserItem.last_result == browser_pace.BLOCKED))).all())
    spent["wanted"] = time.process_time() - began
    began = time.process_time()
    # The open items (waiting, stuck, leased): a few. The closed ones (done or dropped) are tens of thousands and a plan
    # needs one only for a piece of work that has no open item, looked up by its key below.
    items = await session.stream(
        select(*PLAN_ITEM_COLUMNS).where(BrowserItem.owner == owner, BrowserItem.state.in_(OPEN))
        .execution_options(yield_per=PLAN_FETCH))
    async for part in items.partitions(PLAN_FETCH):  # a few hundred rows at a time, the loop given back between
        rows.update({(r.kind, r.target): r for r in part})
        await asyncio.sleep(0)
    open_keys = set(rows)
    for kind in {k for k, _ in wanted}:
        targets = [t for k, t in wanted if k == kind and (k, t) not in open_keys]
        for chunk in _chunks(targets):
            closed = await session.stream(select(*PLAN_ITEM_COLUMNS).where(
                BrowserItem.owner == owner, BrowserItem.kind == kind, BrowserItem.target.in_(chunk),
                BrowserItem.state.in_((DONE, DROPPED))).execution_options(yield_per=PLAN_FETCH))
            async for part in closed.partitions(PLAN_FETCH):
                rows.update({(r.kind, r.target): r for r in part})
            await asyncio.sleep(0)
    spent["items"] = time.process_time() - began
    began = time.process_time()
    for n, ((kind, target), spec) in enumerate(wanted.items(), 1):
        if n % YIELD_EVERY == 0:
            await asyncio.sleep(0)
        row = rows.get((kind, target))
        if row is None:
            plan.adds.append({"id": uuid.uuid4(), "owner": owner, "kind": kind, "target": target, "state": WAITING,
                              "tries": 0, "next_at": now, "created_at": now, **{f: spec[f] for f in FIELDS}})
        elif row.state == WAITING:
            # An owner's first item is stamped with the time of the plan (`_wanted`: the newest goes first), which no
            # stored row ever equals: one that waits at that priority already keeps the stamp it has (otherwise every
            # such item would be filled again at every refresh, and the hourly sweep would log a catch each time). The
            # mark is the plan's own and is on no row (`FIELDS`).
            # A scan has no order of its own to compare: its place is when it was done (a reopen sets it, below), and a
            # waiting scan keeps it, or the next refresh would write None over "scanned longest ago first".
            kept = ("order_at",) if (spec.get("stamped") and row.priority == spec["priority"]) or kind == SCAN else ()
            if changed := {f: spec[f] for f in FIELDS if f not in kept and getattr(row, f) != spec[f]}:
                plan.fills[row.id] = changed
        elif row.state in (DONE, DROPPED):
            done = aware(row.done_at)
            if kind == SCAN and row.state == DONE and done is not None and now - done < _scan_every:
                continue
            values = {f: spec[f] for f in FIELDS}
            if kind == SCAN:
                values["order_at"] = done  # the site scanned longest ago goes first
            # An item opened again starts over: what it last said went with its tries. Left on it, "is stopped" or
            # "not found" would still mark the role's employer text out of reach (the board-copy module of `postings/`)
            # while the new lookup is waiting or made.
            plan.reopens[row.id] = {**values, "state": WAITING, "tries": 0, "next_at": now, "done_at": None,
                                    "code_at": None, "last_result": None, "last_note": None,
                                    "created_at": now}
        elif (row.state == STUCK and row.id in blocked
              and not host_stops.held(host_stops.key_for(row.stuck_link, row.stuck_domain), stopped)
              and not _blocked_elsewhere(blocked[row.id], row.stuck_domain, stopped)):
            # A stop ended it (a refusal is the only way an item ends stuck as blocked) and the host has none in force
            # now, the owner having lifted it in the data: it is read again, as one just made (the owner, 2026-11-15).
            plan.reopens[row.id] = {**{f: spec[f] for f in FIELDS}, "state": WAITING, "tries": 0, "next_at": now,
                                    "done_at": None, "code_at": None, "last_result": None, "last_note": None,
                                    "created_at": now}
            plan.thaws.add(row.id)
        elif row.state == STUCK and spec["code_only"] and not row.was_code_only:
            # Once, when the rule is new for the item: an item a session gave up on, under the shapes the code did not
            # read, is tried again by code with them, and the role is closed as noise if code cannot get it either.
            plan.reopens[row.id] = {**{f: spec[f] for f in FIELDS}, "state": WAITING, "tries": 0, "next_at": now,
                                    "done_at": None, "code_at": None, "last_result": None, "last_note": None,
                                    "created_at": now}
    for n, (key, row) in enumerate(((k, rows[k]) for k in open_keys), 1):
        if key not in wanted and row.state in (WAITING, STUCK):
            plan.drops.append(row.id)
        if n % (YIELD_EVERY * 4) == 0:
            await asyncio.sleep(0)
    spent["compare"] = time.process_time() - began
    return plan


_BLOCKED_AT = re.compile(r"\(at (\S+)\)\s*$")


def _blocked_elsewhere(note: str | None, domain: str, stopped: set[str]) -> bool:
    """Whether the address a refusal was met at (`handback` ends the note of a blocked item with "(at <address>)") is a
    host with a stop in force: the stop is kept under that address's key, which is not always the item's own."""
    if not note or not (found := _BLOCKED_AT.search(note)):
        return False
    try:
        address = br.web_address(found.group(1))
    except br.BrowserError:
        return False
    at = br.domain(address) or domain
    key = host_stops.scope_key(address)
    if host_stops.domain_of(host_stops.host_of_key(key)) != at:
        key = at
    return host_stops.held(key, stopped)


def _chunks[T](items: list[T]) -> list[list[T]]:
    return [items[start:start + CHUNK] for start in range(0, len(items), CHUNK)]


async def _apply(session: AsyncSession, owner: str, plan: _Plan, now: datetime) -> None:
    """Write the plan, in a short transaction of its own, to the rows as they are now: each item that changes is locked
    in id order (an item another transaction holds is left for the next refresh) and looked at again, and is written
    only if it is still in the state the plan found it in (a session that leased it meanwhile keeps it). A new item
    that is there already (another refresh was first) is not added twice."""
    for chunk in _chunks(plan.adds):
        chunk = [{**a, "code_only": bool(a.get("code_only"))} for a in chunk]  # a spec with no word is a session's
        await session.execute(lite_insert(BrowserItem).values(chunk).on_conflict_do_nothing(
            index_elements=["owner", "kind", "target"]))
    # An item added is work for a session (the ones reopened are rows the session saves, which post for themselves).
    added = {queue.browser_ready(a["kind"]) for a in plan.adds}
    if plan.adds:
        for topic in (queue.ready("browser_reader"), queue.ready("pathfinder")):
            queue.post(session, owner, topic, [""] if topic in added else [], cause="core:browser.queue._apply")
    changing = [*plan.fills, *plan.reopens, *plan.drops]
    stuck_of: list[uuid.UUID] = []
    thawed: list[uuid.UUID] = []
    held = await as_read.lock(session, BrowserItem, changing,
                              where=(BrowserItem.state.in_((WAITING, STUCK, DONE, DROPPED)),))
    for row_id in changing:
        if (row := held.rows.get(row_id)) is None:
            continue
        if row_id in plan.fills and row.state == WAITING:
            for column, value in plan.fills[row_id].items():
                setattr(row, column, value)
        elif row_id in plan.thaws and row.state == STUCK and row.last_result == browser_pace.BLOCKED:
            for column, value in plan.reopens[row_id].items():
                setattr(row, column, value)
            if row.role_id is not None:
                thawed.append(row.role_id)
        elif row_id in plan.reopens and (row.state in (DONE, DROPPED) or (row.state == STUCK and not row.code_only)):
            for column, value in plan.reopens[row_id].items():
                setattr(row, column, value)
        elif row_id in plan.drops and row.state in (WAITING, STUCK):
            if row.state == STUCK and row.role_id is not None:
                stuck_of.append(row.role_id)  # the role was sourced or read another way, or left play
            row.state = DROPPED
    if thawed or stuck_of:
        # One statement: the note the stop left on a thawed role (another note, a read that failed, is not the stop's to
        # clear), and every note of a role whose stuck item was dropped (the role was sourced or read another way, or
        # left play).
        await session.execute(update(Opportunity).where(or_(
            Opportunity.id.in_(stuck_of),
            and_(Opportunity.id.in_(thawed), Opportunity.browser_note.like("%is stopped:%")),
        )).values(browser_note=None))
        # The note is read by the deck: a followed board's role it parked (`deck._given_up`) rejoins the walk.
        queue.post(session, owner, queue.DECK_DIRTY, [""], cause="core:browser.queue._apply")
    await _note_aging(session, owner, plan.aging, plan.holding_aging)
    await session.flush()
    await host_stops.end_waiting(session, owner, now)  # a stopped domain's items end with the reason, never wait
    await browser_pace.mark_held(session, owner)


async def _note_aging(session: AsyncSession, owner: str, aging: set[uuid.UUID], held: set[uuid.UUID]) -> None:
    """The reason on a role the queue leaves unchased for its age (`chase.AGING_NOTE`): set on a role with no note,
    taken off a role that holds it and is no longer left. A role keeps any other note it has. The role stays in Followup
    needed either way; only the re-gate closes it. `held` is who held the note when the plan was read (`_plan`): it is
    never read here, under the turn, and each update tests the note again as it is."""
    for chunk in _chunks(sorted(aging - held)):
        await session.execute(update(Opportunity).where(
            Opportunity.owner == owner, Opportunity.id.in_(chunk), Opportunity.browser_note.is_(None))
            .values(browser_note=chase.AGING_NOTE))
    for chunk in _chunks(sorted(held - aging)):
        await session.execute(update(Opportunity).where(
            Opportunity.owner == owner, Opportunity.id.in_(chunk), Opportunity.browser_note == chase.AGING_NOTE)
            .values(browser_note=None))
    if aging != held:  # the deck reads the note (`deck._given_up`)
        queue.post(session, owner, queue.DECK_DIRTY, [""], cause="core:browser.queue._note_aging")


async def refresh(session: AsyncSession, owner: str, now: datetime | None = None) -> int:
    """Make the queue match the roles and sites: an item for each piece of work that has none open (a done or dropped
    one is opened again, a scan only `Settings.scan_again_hours` after its last), and an open one no longer called for
    is dropped (a stuck one too, its role's note cleared: the role was sourced or read another way, or left play). A
    leased item is left to its worker. While the owner has paused the mission nothing changes. This is also the
    queue's seed: the app runs it at every start.

    It reads first (`_plan`, which locks nothing), ends the transaction (`db.release_if_free`: what the caller had
    written is committed with it, and inside a savepoint it is one transaction, as before), and writes (`_apply`) to the
    rows as they are then. The caller ends the transaction the writes are in.

    Only the work queue makes the queue: a `browser.reconcile` to-do runs this, and so do the start, favourites and the
    owner's Run now. The hand-outs, the pool's counts, the housekeeping pass and the schedule's look read it as it
    is. Returns how many items it added, filled, opened again or dropped (0 when the mission is paused)."""
    now = now or datetime.now(UTC)
    plan = await _plan(session, owner, now)
    if plan is None:
        return 0
    await db.release_if_free(session)
    began = time.process_time()
    await _apply(session, owner, plan, now)
    plan.cpu["apply"] = time.process_time() - began
    await db.release_if_free(session)  # the sweep is its own short transaction, the apply's writes already committed
    began = time.process_time()
    await noise.sweep(session, owner)  # roles waiting with no way forward for the code are closed as noise
    plan.cpu["noise"] = time.process_time() - began
    # Debug mode only: where the pass spent this process's CPU, by phase (the performance round's measuring lines).
    night_log.emit_debug(
        "browser", "reconcile.cpu", **{f"{phase}_ms": int(secs * 1000) for phase, secs in plan.cpu.items()},
        adds=len(plan.adds), fills=len(plan.fills), reopens=len(plan.reopens), drops=len(plan.drops))
    return len(plan.adds) + len(plan.fills) + len(plan.reopens) + len(plan.drops)


async def free(session: AsyncSession, owner: str, worker: str, now: datetime | None = None, *,
               mine: Collection[uuid.UUID] = (), scope: str | None = None) -> list[uuid.UUID]:
    """The items a session of this kind of worker could be handed now (or within `WAIT_UP_TO`), one for each domain no
    worker is on, in the order they are handed out (`takeable._order`): how many more sessions the pool may start
    for it (`session_kinds`' walk), and what a claim holds (its first, whose domain is held for the session). Items and
    domains claimed for another session that has not leased yet are left out (`takeable.ask`), and `mine`, the
    items claimed for the caller, are not. With `scope` "owners", only the items the owner waits on
    (`takeable.owners_item`). None while the mission is paused, no site is read in the browser, or a drain is on."""
    now = now or datetime.now(UTC)
    if availability.draining(owner, now) or await br.pullable_sites(session, owner) is None:
        return []
    own = frozenset(m if isinstance(m, uuid.UUID) else uuid.UUID(str(m)) for m in mine)
    taker = (Taker.owners(owner, worker, claimed=own) if scope == "owners"
             else Taker.session(owner, worker, claimed=own, owners_only=False))
    # the walk looks at everything a session might take some day; only `handable` reports, for the hour
    ready = await takeable.ask(session, taker, now, report=False)
    first: dict[str, uuid.UUID] = {}
    for row, _ in ready:
        first.setdefault(row.domain, row.id)
    return list(first.values())


async def waiting_count(session: AsyncSession, owner: str, kinds: tuple[str, ...] | list[str]) -> int:
    """How many items of these kinds wait (ready now or later, not stuck) for a session: an item only the app's code
    takes (`code_only`) is no work for one."""
    return int(await session.scalar(select(func.count(BrowserItem.id)).where(
        BrowserItem.owner == owner, BrowserItem.state == WAITING, BrowserItem.kind.in_(list(kinds)),
        BrowserItem.code_only.is_(False))) or 0)


async def doing(session: AsyncSession, owner: str) -> dict[str, str]:
    """What each browser session is on, by session id, in a few words: "jobs.example.test: Analyst at Initech",
    "scanning Example Jobs", "mapping Example Jobs" (the strip and the Agents page)."""
    rows = (await session.scalars(select(BrowserItem).where(
        BrowserItem.owner == owner, BrowserItem.state == LEASED))).all()
    if not rows:
        return {}
    names = {h: br.site_name(rs) for h, rs in (await br.browser_sites(session, owner)).items()}
    out: dict[str, str] = {}
    for row in rows:
        if not row.leased_by:
            continue
        if row.kind == SCAN:
            words = f"scanning {names.get(row.site or '', row.domain)}"
        elif row.kind == MAP:
            words = f"mapping {names.get(row.site or '', row.domain)}"
        else:
            role = await session.get(Opportunity, row.role_id) if row.role_id is not None else None
            what = f"{role.title} at {role.company}" if role is not None else "a job added by its link"
            words = f"{row.domain}: {'finding the original posting of ' if row.kind == SOURCE else 'reading '}{what}"
        out[row.leased_by] = words
    return out


async def code_doing(session: AsyncSession, owner: str) -> list[dict]:
    """What the app's code checker is on, one entry per item it holds now (none when it holds nothing), in plain words:
    "finding the original posting of a role on jobs.example.test", "reading a posting on example.com". The Agents page
    and the Pipeline show it as the "Code checker" (`pool.listing`)."""
    rows = (await session.scalars(select(BrowserItem).where(
        BrowserItem.owner == owner, BrowserItem.state == LEASED, BrowserItem.leased_by.like(f"{CODE}-%")
    ).order_by(BrowserItem.lease_until))).all()
    return [{"session": row.leased_by or "", "task": (
        f"finding the original posting of a role on {row.domain}" if row.kind == SOURCE
        else f"recording the listings of {row.domain}" if row.kind == RECORD
        else f"reading the page of a posting on {row.domain}" if row.kind == LISTING
        else f"reading a posting on {row.domain}")} for row in rows]


async def _last_handback(session: AsyncSession, owner: str, kinds) -> datetime | None:
    return aware(await session.scalar(select(func.max(BrowserAttempt.at)).where(
        BrowserAttempt.owner == owner, BrowserAttempt.kind.in_(list(kinds)), BrowserAttempt.outcome != NO_RESULT)))


async def stalled(session: AsyncSession, owner: str, worker: str, now: datetime) -> timedelta | None:
    """How long work of this kind has waited ready for a worker with nothing handed back, when that is over `STALL`;
    else None."""
    kinds = WORK[worker]
    oldest = (await takeable.backlog(session, owner, worker, now)).since
    if oldest is None:
        return None
    last = await _last_handback(session, owner, kinds)
    since = max(oldest, last) if last is not None else oldest
    return now - since if now - since > STALL else None


async def health(session: AsyncSession, owner: str, worker: str, now: datetime | None = None) -> str | None:
    """The health line of a kind of worker: items done in the last hour by kind, how many wait and the oldest's age,
    and a stall when there is one. None when it has nothing done or waiting."""
    now = now or datetime.now(UTC)
    kinds = WORK[worker]
    done = Counter((await session.scalars(select(BrowserAttempt.kind).where(
        BrowserAttempt.owner == owner, BrowserAttempt.kind.in_(list(kinds)), BrowserAttempt.outcome != NO_RESULT,
        BrowserAttempt.at >= now - timedelta(hours=1)))).all())
    count, oldest = (backlog := await takeable.backlog(session, owner, worker, now)).count, backlog.since
    if not done and not count:
        return None
    words = "Done in the last hour: " + ", ".join(f"{done[k]} {LABELS[k]}" for k in kinds) + "."
    if scope := await browser_pace.scope_of(session, owner):
        held = int(await session.scalar(select(func.count(BrowserItem.id)).where(
            BrowserItem.owner == owner, BrowserItem.state == WAITING, BrowserItem.kind.in_(list(kinds)),
            BrowserItem.last_note == browser_pace.held_note(scope))) or 0)
        if held:
            words += f" {held} {browser_pace.held_note(scope)}."
    if count:
        words += (f" {count} waiting, the oldest for {browser_pace._ago(now - oldest)}." if oldest
                  else f" {count} waiting.")
    if (stall := await stalled(session, owner, worker, now)) is not None:
        words += f" Stalled: nothing handed back for {browser_pace._ago(stall)} while work waits."
    return words


async def paced(session: AsyncSession, owner: str, worker: str, now: datetime | None = None) -> tuple[int, str | None]:
    """How many of this kind's waiting items wait on a resting site (a block's cooling), and the site most of them are
    on: why the night left them (`pool.night_left`)."""
    now = now or datetime.now(UTC)
    resting = set((await session.scalars(select(BrowserDomain.domain).where(
        BrowserDomain.owner == owner, BrowserDomain.cool_until > now))).all())
    if not resting:
        return 0, None
    on = Counter((await session.scalars(select(BrowserItem.domain).where(
        BrowserItem.owner == owner, BrowserItem.state == WAITING, BrowserItem.kind.in_(list(WORK[worker])),
        BrowserItem.domain.in_(resting)))).all())
    return sum(on.values()), (on.most_common(1)[0][0] if on else None)


#: How many times the minute tick's look at the queue is made when the database answers busy, and the pause between.
WATCH_TRIES, WATCH_RETRY_SECONDS = 3, 1.0


async def watch(session: AsyncSession, owner: str, now: datetime | None = None) -> None:
    """The schedule's look at the queue (every pass): leases that ran out return their items, quiet runs close, and a
    stall is raised. A stall over `STALL` is logged once; one that lasts `STALL_TELLS`
    becomes one Inbox item for the owner, closed when work moves again. A look the database answers busy to (a write
    turn held for 27 seconds by another call, found on the night of 2026-11-29) is made again at once, up to
    `WATCH_TRIES` times, not left for the next minute: what it does is the same each time."""
    for attempt in range(1, WATCH_TRIES + 1):
        try:
            await _watch(session, owner, now)
            return
        except Exception as exc:
            if attempt == WATCH_TRIES or not db.is_busy(exc):
                raise
            log.info("the look at the browser's queue found the database busy (try %d of %d): again", attempt,
                     WATCH_TRIES)
            await asyncio.sleep(WATCH_RETRY_SECONDS)


async def _watch(session: AsyncSession, owner: str, now: datetime | None = None) -> None:
    now = now or datetime.now(UTC)
    await browser_leases.expire(session, owner, now)
    for entry in await br.open_runs(session, owner):
        await browser_leases.settle_run(session, entry, now)
    # A kind the owner paused hands nothing back because they paused it: that is no stall.
    paused = set((await session.scalars(select(AgentKindPause.kind).where(AgentKindPause.owner == owner))).all())
    for worker in WORK:
        key = f"{STALL_KEY}-{worker}"
        stall = None if worker in paused else await stalled(session, owner, worker, now)
        task = await inbox.get_task_by_key(session, owner, key)
        if stall is None:
            _stall_logged.pop((owner, worker), None)
            if task is not None:
                if task.state == TASK_OPEN:
                    task.state, task.done_at = TASK_DONE, now
                    task.note = "You paused this work." if worker in paused else "Browser work moves again."
                task.key = f"{key}-{task.id.hex[:8]}"  # the key is free for the next stall
            continue
        if (owner, worker) not in _stall_logged:
            _stall_logged[(owner, worker)] = now
            log.warning("browser work (%s) stalled: nothing handed back for %s while work waits", worker,
                        browser_pace._ago(stall))
        if stall >= STALL_TELLS and task is None:
            label = "Pathfinder" if worker == PATHFINDER else "browser"
            await inbox.raise_task(
                session, owner, key=key, kind=where.NOTICE_KIND,
                title=(f"The {label} work has stalled: nothing handed back for {browser_pace._ago(stall)} while "
                       "work waits."),
                detail="Check that the agents run and the page browser (Camoufox) opens.")
    await session.flush()


async def silent(session: AsyncSession, owner: str, session_id: str, now: datetime | None = None) -> bool:
    """Whether a browser session that says it is alive has handed nothing back, and made no call, for `LEASE`: then its
    items go back and the runner is told to end it."""
    now = now or datetime.now(UTC)
    entry = await browser_leases._run_of(session, owner, session_id)
    if entry is None:
        return False
    started = entry.started or {}
    last = aware(datetime.fromisoformat(started["last_call"])) if started.get("last_call") else aware(entry.started_at)
    if last is None or now - last < LEASE:
        return False
    await browser_leases.release_session(session, owner, session_id,
                                         "the session handed nothing back for 10 minutes", now)
    return True
