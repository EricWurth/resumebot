"""Read groups: who may be read at the same time, and how fast (the owner, 2026-11-20: "every night we can start
at 1. but we just change the sequence ... Then the next we mix it up ... Blend them within job systems"; and:
"Should we try API reads but maybe slow them down? not hit everything all at once?").

A site read through a job system's reader (`where.adapter_system`, the adapter registry `adapters.ADAPTERS`) belongs to
that job system's group: all its sites share one place in the night, one pace and one read at a time. Any other site is
its own group, named by its host. `group_of` is the one place that says so; the night's reads (`postings/site_reads.py`,
`postings/index.refresh`), the browser queue (`browser/takeable.py`, `browser/items.page_turn`) and the plain HTTP
fetcher (`polite.py`) all ask it.

- **One site of a job system at a time, in every path, groups side by side** (`site_turn`; the owner, 2026-11-24:
  "You can't run 2 [of one job system] at hte sametime. Do one after the next."): a
  group's sites take its one lease in turn, whichever path reads them (the night's listings through `Night.turn`, the
  descriptions and places of a site's postings as one batch, and every plain request of the fetcher that no lease
  covers yet, one by one); a site's own reads share its lease and finish before the next site's begin. Different
  groups run together, bounded by the reads' own gate.
- **The night's sequence** (`Night.sequence`, `Night.order`): the night starts at its usual time; each group begins at
  its own random offset within the first `START_WITHIN` seconds, the order the groups begin in and the order of the
  sites inside a group are drawn again every night (seeded by the night, so the same within one night and not the same
  twice running); what was left unread last night goes first (the owner, 2026-11-24: the order of the boards must be
  random), and inside that tier the draw is weighted by nights unread, so the boards unread longer are more likely to
  come first and all stay random (the owner, 2026-12-03).
- **The night's plan** (`Night.add`, `Night.seconds_for`): the night ends with the off hours (1 to 7 AM unless the owner
  chose other hours), with no limit of its own for a site. The time left is divided among the sites still to be read
  by what last night's requests say each takes (`DEFAULT_PAGES` for a site not read before), so a site that ran long
  leaves the others less and one that was quick leaves them more; a site the night's end comes before is not begun.
- **The pace of a group's plain HTTP reads** (`pace_wait`): never below the group's floor (`floor_seconds`:
shorter for a
  job system whose feed is a published public API, the slower one by default) nor any host's own pace, with the
  existing random factor. During a night the group's requests are spread over the off-hours window left
  (`Pacer.gap`): about the window left over the requests left, recomputed at every request; when the window is over
  the rest finish at the floor.
- **Browser page reads** keep the natural pace (`fetch/natural.py`), counted per group (`js_read_groups`).
- **A calm job system** (`is_calm`: its reader says `calm`; the owner, 2026-11-29: "make the improvements to the API
  process you think will help", after eight person-like visits worked where the feed's night reads drew a 429 on their
  first requests every night): the whole host family is one site to the pace. One feed request is in flight across all
  its tenants (`in_flight`), with the natural pace's random gap between any two; its reads do not begin in the night's
  first minutes but at a random point in the first part of its share of the night (`Night.offset`,
  `CALM_START_SHARE`) and are spread over the rest; a refusal ends that board for the night with no retry, and three
  different boards refused in a row rest the whole system for a day (`calm_refused`, `CALM_BOARDS_TO_REST`; for a
  page-only system, a refusal in the page browser is the only kind), in
  place of "a 429 that answers 429 again after its wait" for this job system only. Every other job system keeps the
  rules above.

Pure apart from the clock and the sleep, which a test replaces (`now`, `sleep`) with the random generator it
draws from."""

import asyncio
import contextlib
import contextvars
import logging
import math
import random
import time
import uuid
import weakref
from collections import Counter
from collections.abc import AsyncIterator, Callable, Iterable, Iterator, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any, TypeVar

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch.fetch import natural, time_box, traffic
from app.jobsearch.work import clock, windows
from app.sites import registry

T = TypeVar("T")
log = logging.getLogger(__name__)

#: A job system's group is named `system:<key>`; any other site's group is its host.
SYSTEM_PREFIX = "system:"
#: Each group begins at its own random moment within this many seconds of the night's start.
START_WITHIN = 600.0
#: The shortest seconds between two plain requests of a job system's group: its feed is a published public job-board API
#: (`Runbook.public_api`), or (the default) the site's own back end.
PUBLIC_API_FLOOR = 2.0
OWN_BACKEND_FLOOR = 6.0
#: A job system's group that has had no request for this long begins a new visit: its first read after that waits the
#: start spread (`pace_wait`).
QUIET_SECONDS = 3600.0
#: A site's expected requests when last night's count is not known.
DEFAULT_PAGES = 3
#: A calm job system's first read of the night is at a random point between these shares of the night's window (never in
#: its first minutes, `START_WITHIN`, nor later than the first third), and its requests are spread over the rest.
CALM_START_SHARE = (0.05, 0.33)
#: A calm job system is rested for the night when this many different boards of it are refused, one after another with
#: no read of it between.
CALM_BOARDS_TO_REST = 3
# The most nights unread that add weight to a board's draw (`Night.order`); never read counts as this.
NIGHTS_CAP = 30

#: What the clock and the sleep are; a test replaces them.
now: Callable[[], float] = time.monotonic
sleep = asyncio.sleep
RNG = random.Random()


def group_of(system: str | None, host: str | None) -> str:
    """The read group of a site: its job system's when the app reads that system (`adapters.ADAPTERS`), else
    its host."""
    if system:
        from app.jobsearch import adapters  # the adapters reach the fetcher, which imports this module

        if system in adapters.ADAPTERS:
            return SYSTEM_PREFIX + system
    return key_of(host)


def key_of(host: str | None) -> str:
    """The host's key: `registry.key_of`, the one host key (lower case, no `www.`, no trailing dot)."""
    return registry.key_of(host)


def group_of_host(host: str | None) -> str:
    """The group of a bare host or domain, by the job system whose runbook covers it (a host the browser queue or the
    fetcher only knows by name); any other host is its own group."""
    runbook = registry.for_host(host)
    return group_of(runbook.key if runbook is not None and runbook.kind == "job_system" else None, host)


def is_system(group: str) -> bool:
    return group.startswith(SYSTEM_PREFIX)


def is_calm(group: str) -> bool:
    """Whether the group is a job system whose reader asks to be read calmly (its `calm` attribute, set by its hook):
    one request at a time across all its hosts, a late and spread start, no retry after a refusal."""
    if not is_system(group):
        return False
    from app.jobsearch import adapters  # the adapters reach the fetcher, which imports this module

    return bool(getattr(adapters.ADAPTERS.get(group.removeprefix(SYSTEM_PREFIX)), "calm", False))


def starts_late(group: str) -> bool:
    """Whether the group's first read waits for a point later in the night (`CALM_START_SHARE`): a calm job system
    read through its feed. One read only in the page browser (its reader's `page_only`) is read at a person's pace and
    begins as any other does (docs/PRD.md 28.5h)."""
    from app.jobsearch import adapters  # (as in `is_calm`)

    return is_calm(group) and not getattr(
        adapters.ADAPTERS.get(group.removeprefix(SYSTEM_PREFIX)), "page_only", False)


def floor_seconds(group: str) -> float:
    """The shortest wait between two plain requests of a job system's group. 0.0 for a group that is no job system's:
    its host's own pace is all that holds it."""
    if not is_system(group):
        return 0.0
    key = group.removeprefix(SYSTEM_PREFIX)
    runbook = next((r for r in registry.current().runbooks if r.key == key), None)
    return PUBLIC_API_FLOOR if runbook is not None and runbook.public_api else OWN_BACKEND_FLOOR


# --- locks that belong to the loop they are used in -----------------------------------------------------------------

_LOCKS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]]" = weakref.WeakKeyDictionary()

#: Who asks for a group's lease: the night's boards and sites (`Night.turn`), a batch of one site's reads (a site's
#: descriptions, `site_turn`), or one request (the fetcher's `_turn`, the shortest, so it is taken first).
TURN, BATCH, SINGLE = "turn", "batch", "single"
#: A site project's learning read (a skill's trial, the check's reads): it ranks after every other kind, is turned away
#: while the night's scan holds, waits for or has planned the group, and is paced on its own (the owner, 2026-12-01).
LEARN = "learn"
#: The groups whose lease the running task holds (it and the tasks it makes): inside one, a read of that group takes no
#: second lease; a request for another group's host takes that group's own.
_HELD: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar("read_leases_held", default=frozenset())


class NightBusy(Exception):
    """An owner's one-off try met a group the night is reading: it is turned away at once, never queued behind every
    board of the night."""


class TurnTimeUp(Exception):
    """A site's turn did not come before the read's time ran out: nothing of it was read, as for a site the clock
    stopped at the gate."""


class ScanHasIt(TurnTimeUp):
    """Learning met a group the night's scan is reading (it holds the lease, waits for it or has the group planned):
    nothing was asked."""


#: A wait for a lease is said when it has lasted this long (seconds), a "still waiting" line follows at the first mark
#: and then at the second one's step, and a lease held over `LEASE_HELD_SAY` seconds is said when it is given up.
WAIT_SAY = 60.0
STILL_FIRST = 300.0
STILL_EVERY = 1800.0
LEASE_HELD_SAY = 900.0


#: Kanban (the owner, 2026-12-03: "the card more to the right goes first before starting new work. So in this case,
#: leads we already have go before new reads."): the roles' item reads and sources the app already holds are further
#: along the board than a new board's listing, so while one of a job system's items could run now a board's turn waits
#: for the lease and the item takes it. What could run now is told by the browser queue (`browser/takeable.py`,
#: `set_ready`): each kind of taker lists, after each full ask, the groups it has an item ready in; a note older than
#: `READY_TTL` seconds reads as none, so a taker that stopped asking (outside its grid's hours, stopped) never holds
#: the boards back. A yield is bounded by `YIELD_SECONDS` of a free lease nobody took, and a turn's own deadline still
#: ends it (`TurnTimeUp`, nothing read, the board goes on the next night): items first, no minimum share for boards.
READY_TTL = 60.0
YIELD_SECONDS = 120.0
#: How often a yielding turn looks again at the notes (seconds); `set_ready` looks at once.
YIELD_RECHECK = 5.0
#: taker -> (when it reported, group -> items ready in it)
_READY: dict[str, tuple[float, dict[str, int]]] = {}


def ready_for(group: str) -> int:
    """How many items some live taker reports ready in the group (0: none, or every note is stale)."""
    at = now()
    return max((counts.get(group, 0) for when, counts in _READY.values() if at - when <= READY_TTL), default=0)


def set_ready(taker: str, ready: "Mapping[str, int] | Iterable[str]") -> None:
    """The groups `taker` has an item ready in after its last full ask (replacing its earlier note; other takers'
    notes stay). A group no longer ready anywhere lets the turns waiting for its lease go on."""
    counts = dict(ready) if isinstance(ready, Mapping) else {g: 1 for g in ready}
    before = {g for g in _all_ready()}
    if counts:
        _READY[taker] = (now(), counts)
    else:
        _READY.pop(taker, None)
    try:
        leases = _LEASES.get(asyncio.get_running_loop(), {})
    except RuntimeError:  # no loop: no lease to look at again
        leases = {}
    for group in before | set(counts):
        if (lease := leases.get(group)) is not None:
            lease.poke()


def _all_ready() -> set[str]:
    at = now()
    return {g for when, counts in _READY.values() if at - when <= READY_TTL for g in counts}


#: The still-waiting lines of a group are one counted line per `STILL_EVERY` (a queue of boards used to write one line
#: each: 8,673 of the night of 2026-12-03's 9,961 warnings), and the turns that ran out of time are one summary line
#: per group, not one line each (`_note_timeout`). Logging only: every waiter waits exactly as before.
_ACTIVE: dict[str, set["_StillWaiting"]] = {}
_LAST_WAITING: dict[str, float] = {}  # group -> when its counted line was last said
_TIMEOUTS: dict[str, list[float]] = {}  # group -> [when the tally began, count, longest wait]


class _StillWaiting:
    """One wait for a lease, counted into its group's still-waiting line: said once per group at 5 minutes, then every
    30 (night log). Cancelled when the wait ends. No task: the event loop's own timer."""

    def __init__(self, group: str, site: str, kind: str, lease: "_Lease", began: float) -> None:
        self.group, self.site, self.kind, self.lease, self.began = group, site, kind, lease, began
        _ACTIVE.setdefault(group, set()).add(self)
        self.handle = asyncio.get_running_loop().call_later(STILL_FIRST, self._say)

    def _say(self) -> None:
        at = now()
        last = _LAST_WAITING.get(self.group)
        if last is None or at - last >= STILL_EVERY:
            _LAST_WAITING[self.group] = at
            _flush_timeouts(self.group)
            waiters = _ACTIVE.get(self.group, ())
            oldest = round(max((at - w.began for w in waiters), default=0.0))
            holder = _holder(self.lease)
            held = float(holder["held_for"]) if isinstance(holder["held_for"], int | float) else 0.0
            traffic.say("lease.waiting", warn=held > LEASE_HELD_SAY or oldest > 900.0, group=self.group,
                        waiting=len(waiters), oldest=oldest, **holder)
        self.handle = asyncio.get_running_loop().call_later(STILL_EVERY, self._say)

    def cancel(self) -> None:
        self.handle.cancel()
        if (waiters := _ACTIVE.get(self.group)) is not None:
            waiters.discard(self)
            if not waiters:
                del _ACTIVE[self.group]


def _note_timeout(group: str, waited: float, queue_empty: bool) -> None:
    """Count one turn that ran out of time into its group's summary line; the line is said when the group's queue is
    empty (the day's end timed every turn out), or when the tally is a whole interval old."""
    tally = _TIMEOUTS.get(group)
    if tally is None:
        if len(_TIMEOUTS) >= 256:  # bounded: the oldest tally goes out first
            _flush_timeouts(next(iter(_TIMEOUTS)))
        tally = _TIMEOUTS[group] = [now(), 0.0, 0.0]
    tally[1] += 1
    tally[2] = max(tally[2], waited)
    if queue_empty or now() - tally[0] >= STILL_EVERY:
        _flush_timeouts(group)


def _flush_timeouts(group: str) -> None:
    if (tally := _TIMEOUTS.pop(group, None)) is not None:
        traffic.say("lease.wait.timeouts", group=group, count=int(tally[1]), longest=round(tally[2]))


def _holder(lease: "_Lease") -> dict[str, object]:
    """Who holds a lease and for how long, for a night line."""
    return {"holder_site": lease.site or "none", "holder_kinds": ",".join(sorted(set(lease.holders))) or "none",
            "held_for": round(now() - lease.since) if lease.since is not None else 0, "queue": len(lease.queue)}


class _Lease:
    """One group's lease: one site holds it, and its reads (any number, in any path) share it; the other sites wait in
    order, an item's request before a site's batch before a new board's turn (right to left on the board, the owner,
    2026-12-03). A lease is handed on only when the holder's last read ends, and then to every waiter of the site
    chosen, so a site's reads finish together before the next site begins. A board's turn does not take a free lease,
    nor is it handed one, while an item of the group could run now (`ready_for`): the lease stays free for the item's
    request, for at most `YIELD_SECONDS`."""

    def __init__(self, group: str = "") -> None:
        self.group = group
        self.site: str | None = None
        self.since: float | None = None  # when the site took it (`now()`), for the wait and held-too-long lines
        self.holders: list[str] = []  # the kind of each read that holds the lease now
        self.queue: list[tuple[str, str, asyncio.Future[None]]] = []  # (site, kind, signal)
        self.yield_since: float | None = None  # when a turn first stood back for a ready item (`now()`)
        self.yield_items = 0
        #: When the lease was handed to each waiter (by its signal's id), until the waiter runs: `windows.late` says how
        #: late it began (debug mode's `gate.late`).
        self.handed: dict[int, float] = {}
        self._timer: asyncio.TimerHandle | None = None

    def _prune(self) -> None:
        self.queue = [e for e in self.queue if not e[2].done()]  # a waiter that gave up is no one waiting

    def _yields(self) -> bool:
        """Whether a board's turn must stand back now: an item of the group could run now and the bound is not spent."""
        if self.yield_since is not None and self.site is None and not any(
                e[1] == TURN and not e[2].done() for e in self.queue):
            self.yield_since, self.yield_items = None, 0  # the turn that stood back is gone: a stale bound is forgotten
        items = ready_for(self.group)
        if not items:
            return False
        if self.yield_since is None:
            self.yield_since, self.yield_items = now(), items
        self.yield_items = max(self.yield_items, items)
        return now() - self.yield_since < YIELD_SECONDS

    def free_for(self, site: str, kind: str = SINGLE) -> bool:
        self._prune()
        if kind in (SINGLE, BATCH):  # a turn or learner queued behind the holder never keeps an item from a free lease
            queued = [e for e in self.queue if e[1] not in (TURN, LEARN)]
        else:
            queued = self.queue
        if not ((self.site is None or self.site == site) and not queued):
            return False
        return not (kind == TURN and self.site is None and self._yields())

    def take(self, site: str, kind: str) -> None:
        if self.site is None:
            self.since = now()
        if self.yield_since is not None:  # the yield ends: an item took the lease, or the bound ran out
            traffic.say("lease.yield", group=self.group, items=self.yield_items,
                        seconds=round(now() - self.yield_since), by=kind)
            self.yield_since, self.yield_items = None, 0
        self.site = site
        self.holders.append(kind)

    def give_up(self, kind: str) -> None:
        self.holders.remove(kind)
        if not self.holders:
            if self.site is not None and self.since is not None and now() - self.since > LEASE_HELD_SAY:
                traffic.say("lease.held", warn=True, site=self.site, held_for=round(now() - self.since))
            self.site, self.since = None, None
            self._hand_on()

    def poke(self) -> None:
        """The notes changed (or a recheck is due): a free lease with waiters is looked at again."""
        if self.site is None and not self.holders:
            self._hand_on()

    def _hand_on(self) -> None:
        self._prune()
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if not self.queue:
            return
        first = (next((e for e in self.queue if e[1] == SINGLE), None)
                 or next((e for e in self.queue if e[1] == BATCH), None)
                 or next((e for e in self.queue if e[1] == TURN), None))
        if first is not None and first[1] == TURN and self._yields():
            # items first: the lease stays free (so the group is not hidden from the queue) and is looked at again
            self._timer = asyncio.get_running_loop().call_later(YIELD_RECHECK, self.poke)
            return
        first = first or self.queue[0]
        for entry in [e for e in self.queue if e[0] == first[0]]:
            self.queue.remove(entry)
            self.take(entry[0], entry[1])
            self.handed[id(entry[2])] = now()
            entry[2].set_result(None)

    def wants(self) -> bool:
        return TURN in self.holders or any(kind == TURN and not signal.done() for _, kind, signal in self.queue)


_LEASES: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, _Lease]]" = weakref.WeakKeyDictionary()


def _lease(group: str) -> _Lease:
    return _LEASES.setdefault(asyncio.get_running_loop(), {}).setdefault(group, _Lease(group))


def night_wants(group: str) -> bool:
    """Whether a night's read holds or waits for the group's lease now. An owner's one-off try that finds it so is
    turned away at once, never queued behind the night's boards. A task that is done is no waiter, whatever left it
    here (found live: a try turned away for hours by a night nobody was reading)."""
    lease = _LEASES.get(asyncio.get_running_loop(), {}).get(group)
    return lease is not None and lease.wants()


def scan_reading(group: str) -> bool:
    """Whether the night's scan has this group: a read that is not learning holds its lease or waits for it, or the
    night has a site of it planned, or has begun it and still sleeps its start offset. Learning never reads such a
    group. Read only: no lease is made."""
    lease = _LEASES.get(asyncio.get_running_loop(), {}).get(group)
    if lease is not None:
        if any(kind != LEARN for kind in lease.holders):
            return True
        if any(kind != LEARN and not signal.done() for _, kind, signal in lease.queue):
            return True
    return ACTIVE is not None and ACTIVE.pending(group)


def held_sites() -> set[str]:
    """The groups whose lease some task of this loop holds a site of now. Read only (`browser/takeable.py`)."""
    leases = _LEASES.get(asyncio.get_running_loop(), {})
    return {key for key, lease in leases.items() if lease.site is not None}


def holding() -> bool:
    """Whether the running task holds some group's lease (`site_turn`)."""
    return bool(_HELD.get())


@contextlib.asynccontextmanager
async def site_turn(group: str, site: str, kind: str = BATCH, *, deadline: float | None = None) -> AsyncIterator[None]:
    """The group's lease for one site's reads: one site of a group at a time, whichever path reads it (the owner,
    2026-11-24: "Do one after the next."). Reads of the same site share it;
    another site waits until the holder's last read is over. Inside a lease of the group nothing more is taken (a read
    that calls another is no new site). `deadline` (a `now()` moment): a turn that has not come by then raises
    `TurnTimeUp`, nothing read."""
    held = _HELD.get()
    if group in held:
        yield
        return
    if kind == LEARN and scan_reading(group):
        raise ScanHasIt(f"the scan is reading {group}: learning waits")
    lease = _lease(group)
    if lease.free_for(site, kind):
        lease.take(site, kind)
    elif kind in (SINGLE, LEARN) and any(group < other for other in held):
        # A request for another job system's host, from a task that already holds a lease of a system that sorts after
        # this one, never waits: the leases are taken in the order of their names, so two tasks holding two systems
        # cannot each wait for the other's (found in the 2026-12-01 code review). It reads nothing and the read goes on
        # the next night, as for any turn that does not come in time.
        raise TurnTimeUp(f"the turn of a site of {group} is held while this task holds another job system's")
    else:
        signal: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        entry = (site, kind, signal)
        if kind != LEARN:  # the scan has come: a learner that queued is turned away at once
            for waiting in [e for e in lease.queue if e[1] == LEARN and not e[2].done()]:
                lease.queue.remove(waiting)
                waiting[2].set_exception(ScanHasIt(f"the scan came for {group} while learning waited"))
        lease.queue.append(entry)
        if lease.site is None:  # a free lease a turn stood back from: looked at again, so it is never forgotten
            lease.poke()
        began, holder, outcome = now(), _holder(lease), "handed"
        still = _StillWaiting(group, site, kind, lease, began)
        try:
            # the box's clock stops for the lease
            async with time_box.waiting(f"the turn of a site of {group}", "lease"):
                if deadline is None:
                    await signal
                else:
                    await asyncio.wait_for(signal, max(deadline - now(), 0.0))
        except BaseException as exc:
            outcome = "timeout" if isinstance(exc, TimeoutError) else "cancelled"
            if signal.done() and not signal.cancelled() and signal.exception() is None:
                # handed the lease as it gave up: let it go again (a learner turned away was handed nothing)
                lease.give_up(kind)
            elif entry in lease.queue:
                lease.queue.remove(entry)
            if isinstance(exc, TimeoutError):
                raise TurnTimeUp(f"the read ran out of its time before the turn of a site of {group} came") from None
            raise
        finally:
            still.cancel()
            handed = lease.handed.pop(id(signal), None)
            if handed is not None and outcome == "handed":
                windows.late("lease", now() - handed)  # the lease was free for the waiter at `handed`; it ran just now
            if (waited := now() - began) > WAIT_SAY and outcome == "timeout":  # counted, said once per group
                _note_timeout(group, waited, not lease.queue)
            elif waited > WAIT_SAY:  # said when it ends: who held it, for how long
                traffic.say("lease.wait", warn=waited > 900.0, group=group, site=site, kind=kind, outcome=outcome,
                            waited=round(waited), **holder)
    token = _HELD.set(held | {group})
    try:
        yield
    finally:
        _HELD.reset(token)
        lease.give_up(kind)


#: How long a page load of the browser waits for its job system's lease before it gives the load up (seconds).
PAGE_TURN_WAIT = 120.0


@contextlib.asynccontextmanager
async def page_turn_lease(host: str | None) -> AsyncIterator[None]:
    """The lease of the host's job system for one page load of the app's browser, whoever loads it (a session's page
    tool, the digest, the code-first worker): no two sites of a job system are loaded at once (the owner, 2026-11-24).
    A host that is no job system's takes none. A turn that does not come within `PAGE_TURN_WAIT` raises `TurnTimeUp`,
    nothing loaded."""
    group = group_of_host(host)
    if not is_system(group):
        yield
        return
    async with site_turn(group, key_of(host), SINGLE, deadline=now() + PAGE_TURN_WAIT):
        yield


@contextlib.asynccontextmanager
async def in_flight(group: str) -> AsyncIterator[None]:
    """The one request a calm job system has in flight across every host of its family, from its wait to its answer
    being in. Only the group's own request holds it: a task that holds it already takes no second one."""
    key = "flight:" + group
    if key in _FLYING.get():
        yield
        return
    lock = _lock(key)
    # the box's clock stops for the wait only
    async with time_box.waiting(f"the one request of {group} in flight", "flight"):
        await lock.acquire()
    token = _FLYING.set(_FLYING.get() | {key})
    try:
        yield
    finally:
        _FLYING.reset(token)
        lock.release()


_FLYING: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar("read_in_flight", default=frozenset())
#: The calm groups' boards refused one after another since the group was last read (`calm_refused`).
_REFUSED_BOARDS: dict[str, list[str]] = {}


def calm_refused(group: str, board: str) -> bool:
    """A calm job system's board was refused. True when this makes `CALM_BOARDS_TO_REST` different boards refused in a
    row, with no read of the system between: the whole system rests (`polite`). The same board again counts once."""
    boards = _REFUSED_BOARDS.setdefault(group, [])
    if board not in boards:
        boards.append(board)
    return len(boards) >= CALM_BOARDS_TO_REST


def calm_read(group: str) -> None:
    """A page of the calm job system was read: the boards refused in a row are forgotten."""
    _REFUSED_BOARDS.pop(group, None)


def sites_in_order(night: "Night | None", group: str, sites: Iterable[str]) -> list[str]:
    """The sites of one group in the order tonight's reads take them: the night's own draw (`Night.order`, the same all
    night and new the next), or, with no night read yet, the draw of the last night opened."""
    return (night or _current_night()).order(group, list(dict.fromkeys(sites)))


def size_plan(host: str | None, pages_left: int) -> None:
    """The board being read at `host` says how many pages it still has: the night's plan for its job system's group is
    raised to hold them (`Night.size_for`). Nothing for a host that is no job system's, or with no night being read."""
    group = group_of_host(host)
    if ACTIVE is not None and is_system(group) and not _ONE_OFF.get():
        ACTIVE.size_for(group, pages_left)


def _current_night() -> "Night":
    """The night opened for the owner's day today, or the draw of today's date when none is (a night made on an
    earlier owner day is not today's: `Night.day`; one with no day is used as it is)."""
    from app.jobsearch.work import hours

    at = datetime.now(UTC)
    if ACTIVE is not None and (ACTIVE.day is None or ACTIVE.day == hours.day_of(at)):
        return ACTIVE
    return Night(night_key(at))


def _lock(name: str) -> asyncio.Lock:
    return _LOCKS.setdefault(asyncio.get_running_loop(), {}).setdefault(name, asyncio.Lock())


@contextlib.asynccontextmanager
async def _pace_lock(name: str) -> AsyncIterator[None]:
    """The group's pace lock, the wait for it timed as a `lease` wait in the time ledger (`work/clock.py`)."""
    lock = _lock(name)
    with clock.wait("lease"):
        await lock.acquire()
    try:
        yield
    finally:
        lock.release()


# --- the pace of a group's plain requests ---------------------------------------------------------------------------


#: The wait between two requests of a spread group: lognormal around the planned mean (`SIGMA`), clipped to the
#: floor and
#: `CLIP` times the mean, and about one request in `LONG_ONE_IN` waits `LONG_BY` times longer on top (the owner,
#: 2026-11-20: no fixed interval shows). The base mean is lowered so the whole keeps the planned mean.
SIGMA = 0.5
CLIP = 4.0
LONG_ONE_IN = 10
LONG_BY = (2.0, 5.0)
#: The requests a group plans for are padded by this share, drawn anew each night and for each group.
PAD = (0.10, 0.50)


def draw(mean: float, least: float, rng: random.Random) -> float:
    """One wait around `mean` seconds, never below `least`."""
    if mean <= 0:
        return least
    extra = 1 + (sum(LONG_BY) / 2 - 1) / LONG_ONE_IN
    base = mean / extra
    wait = min(rng.lognormvariate(math.log(base) - SIGMA ** 2 / 2, SIGMA), CLIP * base)
    if rng.randrange(LONG_ONE_IN) == 0:
        wait *= rng.uniform(*LONG_BY)
    return max(wait, least)


class Pacer:
    """When a group's next plain request may go. `left` requests are expected before `end` (a `now()` moment,
    None for no
    window): the gap is about the time left over the requests left, drawn around with the random factor, and never
    below `floor` or the host's own pace."""

    def __init__(self, floor: float, rng: random.Random | None = None) -> None:
        self.floor = floor
        self.rng = rng or RNG
        self.left = 0
        self.end: float | None = None
        self.last: float | None = None
        #: Whose board the last request was for (the lease's site, or the host): a request for another is a new board.
        self.last_visit: str | None = None
        #: The night's own start offset (`Night.turn`) already spread this group's first read.
        self.spread_done = False
        self.done = 0
        #: The boards of this group still waiting tonight, and the requests a board takes (at least one): the gap
        #: follows the larger of the planned `left` and the work actually waiting (the owner, 2026-12-04).
        self.waiting: Callable[[], int] = lambda: 0
        self.per_board = 1.0

    def gap(self, at: float, host_pace: float = 0.0, *, held: bool = False) -> float:
        """The seconds between the last request and the next. The planned mean is the time left over the requests left;
        the wait is drawn around it from a skewed distribution (`draw`), never a fixed interval. `held`: the pace is a
        site's own ask and nothing is drawn."""
        least = max(self.floor, host_pace)
        mean = self.mean_gap(at)
        if mean is None:
            return least
        return max(mean if held else draw(mean, least, self.rng), least)

    def mean_gap(self, at: float) -> float | None:
        """The planned mean of the gap (the time left over the requests left), None when no window plans one."""
        if self.end is None or (self.left <= 0 and self.waiting() <= 0):
            return None
        left = max(self.left, math.ceil(self.waiting() * max(self.per_board, 1.0)))
        return (self.end - at) / left

    def slow(self, factor: float, most: float) -> float:
        """Raise the floor by `factor`, never past `most` (nor below where it is): a back-off after a 429."""
        self.floor = min(self.floor * factor, max(most, self.floor))
        return self.floor

    def took(self) -> None:
        self.left = max(self.left - 1, 0)
        self.done += 1


def _ident(item: object) -> str:
    """What names an item of an order across the day: its source id, id or name, else its text."""
    for name in ("source_id", "id", "name"):
        if (found := getattr(item, name, None)) is not None:
            return str(found)
    return str(item)


class Night:
    """One night's read of the groups: when it began, the window it has, each group's pacer and who has begun."""

    def __init__(self, key: str, *, window_seconds: float | None = None, rng: random.Random | None = None) -> None:
        self.key = key
        #: The owner's calendar day this night was begun for (`begin`); None for a night made without one.
        self.day: date | None = None
        #: The sites still to be read, by id, as (the lane they take turns in, the requests last night's read says they
        #: take): the time left is divided among them (`seconds_for`).
        self.planned: dict[str, tuple[str, float]] = {}
        #: What last night's read of each group made, and the sites of the group tonight (`add` spreads the first over
        #: the second).
        self.last_by_group: dict[str, int] = {}
        self.sites_in: Counter[str] = Counter()
        self.spread = True  # False for an owner's one-off try (`one_off`): no start offset, no window
        self.began = now()
        #: Where the start offsets are counted from: the night's beginning, or the block's when a restart found it
        #: under way (`begin`).
        self.start_base = self.began
        self.end = self.began + window_seconds if window_seconds is not None and window_seconds > 0 else None
        self.rng = rng or RNG
        self.pacers: dict[str, Pacer] = {}
        self.started: set[str] = set()
        #: The groups whose start offset has been slept, and where a group's start is (a `now()` moment) while its
        #: first turn waits for it: a turn of a started group that has not finished waiting waits for the same moment.
        self.waited: set[str] = set()
        self.start_at: dict[str, float] = {}
        #: A restart found the day's block already under way: what the stored counts said then, by group (`begin`).
        self.carried: dict[str, int] = {}
        self.carried_boards: dict[str, int] = {}
        #: The boards each group has finished tonight (`done`): kept with the requests for the next night's plan.
        self.boards_done: Counter[str] = Counter()
        #: The group of each site still to be read tonight (`add`, `done`): what learning must not read (`pending`).
        self.site_groups: dict[str, str] = {}
        self.restarted = False
        #: What tonight's calls to `expect` have planned for each group (requests before the pad, and with it), and the
        #: boards they owe in all, with how many boards each group had done when the block began (`finished`).
        self.plan_asked: dict[str, int] = {}
        self.plan_stored: dict[str, int] = {}
        self.plan_per_board: dict[str, float] = {}
        self.plan_left: dict[str, int] = {}
        self.owed: Counter[str] = Counter()
        self.expected_by: dict[str, object] = {}  # the run that last expected each group (`expect`)
        self.done_at_block: Counter[str] = Counter()
        #: The day's ticked seconds still to come (`hours.ticked_left_today` over the grids of the missions that read
        #: the network), set by `begin`: the time a site's share is taken from, so the day's time is divided over the
        #: day's sites whatever blocks it is made of. None: the time left of the read's own window (`end`).
        self.day_left: Callable[[], float] | None = None

    def new_block(self, window_seconds: float | None) -> None:
        """The day's next block of ticked hours has begun (the owner, 2026-11-28: a read cut at a block's end goes on
        in the day's next block): the window and each group's plan are made again for it, while what the day has
        drawn (its order, who has begun, the requests made) stays. The sites still to be read are added again by the
        read that has them."""
        self.began = now()
        self.start_base = self.began
        self.end = self.began + window_seconds if window_seconds is not None and window_seconds > 0 else None
        self.planned.clear()
        self.site_groups.clear()
        self.plan_asked.clear()
        self.plan_stored.clear()
        self.plan_per_board.clear()
        self.plan_left.clear()
        self.owed.clear()
        self.expected_by.clear()
        self.done_at_block = Counter(self.boards_done)
        self.sites_in.clear()
        for pacer in self.pacers.values():
            pacer.left = 0
            pacer.end = self.end

    def finished(self, group: str) -> bool:
        """Whether this block's read of the group is done: every board owed to it since the block began is done and no
        site of it is still to be read. A read cut by a block's end, a restart or a deadline leaves boards unread."""
        if group in self.site_groups.values():
            return False
        return self.boards_done[group] - self.done_at_block[group] >= self.owed[group]

    def pacer(self, group: str) -> Pacer:
        found = self.pacers.get(group)
        if found is None:
            found = self.pacers[group] = Pacer(floor_seconds(group), self.rng)
            found.end = self.end
            found.waiting = lambda g=group: sum(1 for v in self.site_groups.values() if v == g)
        return found

    def _new_run(self, group: str) -> None:
        """A second run of the read in the same block expects its own boards, not the first run's again: what the
        group was expected to owe is dropped (the parts of one run keep adding up, `expect`). The boards the group has
        done count from here (`finished`)."""
        pacer = self.pacer(group)
        pacer.left = max(pacer.left - self.plan_left.pop(group, 0), 0)
        self.owed.pop(group, None)
        self.plan_asked.pop(group, None)
        self.sites_in.pop(group, None)
        self.done_at_block[group] = self.boards_done[group]

    def expect(self, group: str, sites: int, last_requests: int = 0, last_boards: int = 0) -> None:
        """The group's reads of this call, `sites` of them: what the window is spread over. The larger of last night's
        count and the boards owed times what a board took when last read stands for the whole group when it is known;
        else each site is a few pages (`DEFAULT_PAGES`; a count stored with no per-board figure plans at least that
        for every board owed, as a first read of a small system took 70 requests a board where one was counted). A
        group's boards are begun by more than one call at once (found 2026-12-11: the small call came first and a
        group owing 322 boards was planned for 12): the plan is the larger of the stored count and every board owed by
        every call so far, so it is the same in whatever order the calls come and only a later call's own boards
        raise it (the owner, 2026-12-03, "1. B")."""
        from app.jobsearch.postings.read_progress import READ_RUN  # (a higher layer: no import at the top)

        run = READ_RUN.get()
        if group in self.expected_by and self.expected_by[group] != run:
            self._new_run(group)
        self.expected_by[group] = run
        pacer = self.pacer(group)
        per_board = last_requests / last_boards if last_requests > 0 and last_boards > 0 else 0.0
        if per_board > 0:
            pacer.per_board = max(per_board, 1.0)
            self.plan_per_board[group] = per_board
        self.owed[group] += sites
        self.plan_stored[group] = max(self.plan_stored.get(group, 0), last_requests)
        # Every board the group owes tonight, whichever call brought it, at what a board took (a few pages when that
        # is not known): the same plan in whatever order the calls come, and a later call only adds its own boards.
        pages = self.plan_per_board.get(group) or float(DEFAULT_PAGES)
        counted = max(self.plan_stored[group], math.ceil(self.owed[group] * pages))
        self.plan_asked[group] = counted
        pad = random.Random(f"{self.key}|{group}|pad").uniform(*PAD)  # new each night and for each group
        planned = math.ceil(counted * (1 + pad))
        pacer.left += planned - self.plan_left.get(group, 0)
        self.plan_left[group] = planned
        if traffic.allow(("plan", self.key, group, counted), 1, 3600.0):
            window = (self.end - self.began) if self.end is not None else 0.0
            traffic.say("plan.group", group=group, night=self.key, counted=counted, stored=last_requests,
                        sites=sites, boards_owed=sites, per_board=round(per_board, 2),
                        pad=round(pad, 2), planned_left=pacer.left, window_s=round(window),
                        offset_s=round(self.offset(group)), floor_s=pacer.floor,
                        planned_gap_s=round(window / pacer.left, 1) if window > 0 and pacer.left > 0 else "none")

    def size_for(self, group: str, pages_left: int) -> None:
        """A board of this group says, after its first page, how many pages are still to come: the plan is never
        smaller than those pages and the other boards of the group still waiting (a board's page count comes from its
        own list, not from the last night's count of a read that may have been cut short). Only ever raises the plan."""
        pacer = self.pacer(group)
        others = max(pacer.waiting() - 1, 0)
        pacer.left = max(pacer.left, max(pages_left, 0) + math.ceil(others * max(pacer.per_board, 1.0)))

    def add(self, site: str, group: str, lane: str) -> None:
        """A site to be read tonight, one of the sites that take turns in `lane`: a page site's lane is the one browser,
        any other's its own group. Its weight is the group's requests last night over the group's sites tonight, or a
        few pages (`DEFAULT_PAGES`) when it was not read."""
        last = self.last_by_group.get(group, 0)
        self.planned[site] = (lane, last / max(self.sites_in[group], 1) if last > 0 else float(DEFAULT_PAGES))
        self.site_groups[site] = group

    def pending(self, group: str) -> bool:
        """Whether the live night still has this group to read: a site of it is planned, or the group has begun and
        sleeps its start offset still. Learning yields to it."""
        if self.end is not None and now() >= self.end:
            return False
        return group in self.site_groups.values() or (group in self.started and group not in self.waited)

    def seconds_for(self, site: str) -> float | None:
        """The seconds this site may take from now: the time the day has left (its ticked hours still to come, and at
        least the read's own window), in proportion to what it takes of everything still to be read in its lane
        (itself included). The read's own end (`polite.READ_BY`, the block's) is the limit of what it is then given.
        None when the read has no end (an owner's try)."""
        mine = self.planned.get(site)
        if mine is None or self.end is None:
            return None
        lane, weight = mine
        rest = sum(w for ln, w in self.planned.values() if ln == lane)
        left = max(self.end - now(), 0.0)
        if self.day_left is not None:
            left = max(left, self.day_left())
        return left * weight / rest if rest > 0 else None

    def done(self, site: str) -> None:
        """The site is read (or given up): what is left of the night is divided among the others."""
        self.planned.pop(site, None)
        group = self.site_groups.pop(site, None)
        if group is not None:
            self.boards_done[group] += 1

    def sequence(self, names: Iterable[str], first: Callable[[str], bool] = lambda _: False) -> list[str]:
        """The groups in the order tonight's reads begin them: drawn again each night (seeded by the night, so the same
        within one night), the groups with something left unread last night first."""
        out = list(dict.fromkeys(names))
        random.Random(f"{self.key}|groups").shuffle(out)
        return [g for g in out if first(g)] + [g for g in out if not first(g)]

    def offset(self, group: str) -> float:
        """Where in the first `START_WITHIN` seconds the group begins: the same for the night, different
        between groups. A calm job system's begins later: at a random point between `CALM_START_SHARE` of the night's
        window, never in its first minutes."""
        rng = random.Random(f"{self.key}|{group}|start")
        if starts_late(group) and self.end is not None:
            window = self.end - self.start_base
            low, high = (window * share for share in CALM_START_SHARE)
            return rng.uniform(max(low, START_WITHIN), max(high, START_WITHIN))
        return rng.uniform(0.0, START_WITHIN)

    def order(self, group: str, items: Sequence[T], unread: Callable[[T], bool] = lambda _: False,
              nights_unread: Callable[[T], float] = lambda _: 0.0) -> list[T]:
        """The group's items in tonight's order: drawn again each night (seeded by the night, not the same
        twice running), those left unread last night first (the owner, 2026-11-24), and inside each of those two
        tiers a weighted random draw without replacement (Efraimidis-Spirakis: key = u ** (1 / weight), best key
        first), the weight 1 + the nights unread (`nights_unread`, owner days since the last read, `inf` for never,
        capped at `NIGHTS_CAP`), so the boards unread longer are more likely to come first, all still random, and a job
        system whose night covers only part of its boards rotates through all of them (the owner, 2026-12-03: "We
        should be doing them somewhat randomly still. but weight them by recency."). One seeded draw per night and
        group, so the order is the same all day."""
        out = list(items)
        # Each item draws its own number from a seed of the night, the group and the item, so the boards left for the
        # day's next block come in the order they had in the day's first (deep review 2, item 70).
        keys = [(1.0 - random.Random(f"{self.key}|{group}|order|{_ident(i)}").random())
                ** (1.0 / (1.0 + min(nights_unread(i), NIGHTS_CAP))) for i in out]
        drawn = sorted(range(len(out)), key=lambda n: (not unread(out[n]), -keys[n]))
        return [out[n] for n in drawn]

    @contextlib.asynccontextmanager
    async def turn(self, group: str, site: str | None = None, *, deadline: float | None = None) -> AsyncIterator[None]:
        """The group's turn to read one site (`site_turn`): one site at a time per group, in every path. The group's
        first read waits for its offset (never in an owner's one-off try: nothing is spread over a night). A one-off
        try is turned away (`NightBusy`) when the night holds or waits for the group, so it never queues behind the
        night's boards. A read with no site named is a site of its own. `deadline` (a `now()` moment, the read's end):
        a turn that has not come by then raises `TurnTimeUp`, and the first read's start offset is never slept past it
        (found live, 2026-11-29: a part still queued for turns half an hour after the night's end)."""
        if not self.spread and night_wants(group):  # the night is reading this job system: a try never queues
            raise NightBusy("the night is reading this job system now; try again after it")
        if self.spread and group not in self.waited and (group not in self.started or group in self.start_at):
            # The start offset is slept before the group's lease is taken, never while holding it (found 2026-12-01: a
            # calm job system's late start held the lease and every other read of the group queued behind it).
            if group not in self.started:
                self.started.add(group)
                self.start_at[group] = now() + max(self.offset(group) - (now() - self.start_base), 0.0)
            wait = self.start_at[group] - now()
            if deadline is not None:
                wait = min(wait, max(deadline - now(), 0.0))
            if wait > 0:
                if traffic.allow(("offset", self.key, group), 1, 86400.0):
                    traffic.say("offset.sleep", group=group, seconds=round(wait), holding_lease=holding(),
                                held_lease=int(bool(holding())))
                with clock.wait("offset"):  # the calm-offset sleep: the owner's pace, not work
                    await sleep(wait)
            if deadline is None or now() < deadline:
                self.waited.add(group)
        async with site_turn(group, site if site is not None else f"{group}#{uuid.uuid4().hex}", TURN,
                             deadline=deadline):
            if self.spread:
                self.pacer(group).spread_done = True
            token = _NIGHTLY.set(self.spread)
            try:
                yield
            finally:
                _NIGHTLY.reset(token)

    async def save_requests(self, session: AsyncSession, owner: str, final: bool = False) -> None:
        """Keep how many requests each group has made so far (what `save` keeps at the end), as each board ends: the
        count is the group's running total, so keeping it again replaces it, and a read killed in the middle leaves
        the next night's plan the requests it had made."""
        for group, pacer in list(self.pacers.items()):
            if pacer.done:
                row = await group_row(session, owner, group)
                # A restart begins the process's own count again: the night's count is the larger of what was stored
                # when the restart found the night under way and what this process has made (found 2026-12-01).
                kept = max(pacer.done, self.carried.get(group, 0))
                boards = max(self.boards_done[group], self.carried_boards.get(group, 0))
                if not (final and self.finished(group)):
                    # A read cut short (a block's end, a restart, a deadline), or a checkpoint taken while boards are
                    # still being begun, says only what it got through: it may raise the stored count, never lower
                    # it; only the read's end (`save`) lowers it (found 2026-12-11: 336 stored, then 1).
                    kept, boards = max(kept, row.last_requests), max(boards, row.last_boards)
                elif row.last_requests and kept * 2 < row.last_requests and traffic.allow(("shrink", group), 1, 3600.0):
                    traffic.say("plan.shrink", warn=True, group=group, stored=row.last_requests, new=kept,
                                this_process=pacer.done, carried=self.carried.get(group, 0))
                row.last_requests = kept
                row.last_boards = boards
        await session.flush()

    async def save(self, session: AsyncSession, owner: str) -> None:
        """Keep how many requests each group made, for the next night's window to be spread over."""
        await self.save_requests(session, owner, final=True)
        from app.jobsearch.fetch import refusal_log  # (it imports this module)
        for group in self.pacers:
            refusal_log.write_night_line(group)
        await session.flush()


#: Set while the night's reads (`Night.turn`) and the code worker read: their reads of a job system go the way a visit
#: does (`pace_wait`: a start spread, a gap between one employer's board and the next). An owner's own read (Go, a
#: one-off try) is not one and waits only the group's pace.
_NIGHTLY: contextvars.ContextVar[bool] = contextvars.ContextVar("read_nightly", default=False)


def nightly() -> contextvars.Token[bool]:
    """Mark the running task as one that reads for the night (the code worker's loop); the token resets it."""
    return _NIGHTLY.set(True)


#: The night being read now: the fetcher's waits (`pace_wait`) take their pacer from it.
ACTIVE: Night | None = None
#: Set while an owner's one-off try of one site is read (`one_off`): its reads are no part of a night.
_ONE_OFF: contextvars.ContextVar[bool] = contextvars.ContextVar("read_one_off", default=False)
_NIGHTS: dict[tuple[str, str], Night] = {}
_DEFAULT: dict[str, Pacer] = {}
#: Learning's own pacer for each job system's group (`pace_wait`, `learning`): never the night's.
_LEARN: dict[str, Pacer] = {}


@contextlib.contextmanager
def one_off() -> Iterator[None]:
    """An owner's one-off try of one site, not a night's read: no random start offset and no window to spread the
    requests over, and it neither joins nor replaces the night being read. The group's own pace between requests
    (its floor and the host's pace) holds as always."""
    token = _ONE_OFF.set(True)
    try:
        yield
    finally:
        _ONE_OFF.reset(token)


def block_left(settings, at: datetime, mission: "str | Sequence[str] | None" = None) -> float:
    """The seconds a read begun at `at` has: what is left of the block of ticked hours it is in (on the grid of
    `mission`, the grids of the missions that read the network by default), the day's end when the block never
    ends. A read the owner starts outside every ticked hour is given the length of the next block (an hour at least),
    as a read outside the window always was."""
    from app.jobsearch.work import hours

    mission = hours.DAY if mission is None else mission
    at = at.astimezone(UTC)
    if (ends := hours.block_ends(settings, mission, at)) is not None:
        return (ends - at).total_seconds()
    if hours.in_ticked(settings, mission, at):  # a block with no end: the day is its limit
        return (hours.day_end(hours.day_of(at)) - at).total_seconds()
    first = hours.next_ticked(settings, mission, at)
    over = hours.block_ends(settings, mission, first) if first is not None else None
    length = over - first if first is not None and over is not None else hours.DAY_LENGTH
    return max(length, hours.HOUR).total_seconds()


def night_key(at: datetime) -> str:
    """The key of the night an instant belongs to: the owner's calendar day, as `begin` keys it."""
    from app.jobsearch.work import hours

    return hours.day_of(at).isoformat()


def _block_start(settings, at: datetime) -> datetime | None:
    """When the block of ticked hours the read at `at` is in began: the latest start among the grids of the missions
    that search that tick `at`. The union's start would be earlier than a read's own grid's when the grids differ, and
    a first read of the later grid was taken for a restart (deep review 2, item 23). None when no grid has a start."""
    from app.jobsearch.work import hours

    starts = [began for mission in hours.DAY if (began := hours.block_began(settings, mission, at)) is not None]
    return max(starts, default=None)


async def begin(session: AsyncSession, owner: str, at: datetime, sites: Iterable[str]) -> Night:
    """Open (or go on with) today's read of `owner`'s groups: `sites` is the group of each site about to be read. The
    window is what is left of the block of ticked hours the read is in (the day's next block makes a new one, the day's
    order stays); the expected requests are the last day's counts or a default."""
    from app.jobsearch.fetch import polite
    from app.jobsearch.models import ReadGroup
    from app.jobsearch.profile import store as profile_store
    from app.jobsearch.work import hours

    if _ONE_OFF.get():  # a try of one site: a night of its own, with no window and no offset, kept nowhere
        alone = Night(night_key(at))
        alone.spread = False
        return alone
    settings = (await profile_store.current(session, owner)).settings
    # A night is the owner's calendar day (`hours.day_of`: the owner, 2026-11-28, "Just one calendar day?"), so its
    # order is drawn once and is the same in every block of the day, and new the next day.
    key = (owner, hours.day_of(at).isoformat())
    night = _NIGHTS.get(key)
    made = night is None  # no night in memory: a fresh process, or the day's first read
    # The read ends where its block of ticked hours does (`polite.READ_BY`, `block_left`): the requests are spread over
    # the time the read has, never over a window it will not be given (found live, 2026-11-23: boards waited hours
    # past the limit, for a pace worked out over the whole night).
    by = polite.READ_BY.get()
    left = by - now() if by is not None else block_left(settings, at)
    if night is None:
        _NIGHTS.clear()  # one night at a time is kept
        _DEFAULT.clear()  # a back-off made outside a night ends with the day
        _LEARN.clear()
        _REFUSED_BOARDS.clear()  # so do the boards refused in a row
        night = _NIGHTS[key] = Night(key[1], window_seconds=left)
        night.day = hours.day_of(at)
        # A night begun with its block already under way is a restart's (the process's memory of the night is gone):
        # the night's start is the block's, so a group's start offset is not drawn again from now (found 2026-12-01: a
        # calm job system read nothing from 03:43 to 07:00 across two restarts).
        began = _block_start(settings, at)
        into = (at - began).total_seconds() if began is not None else 0.0
        if into > START_WITHIN:
            night.start_base = now() - into
            night.restarted = True
        from app.jobsearch.fetch import refusal_log  # (it imports this module)
        refusal_log.new_night(key[1])  # the refusal log's counts begin again with the day
    elif (night.end is not None and now() >= night.end) or (night.end is None and left > 0):
        # the block the day's night was made for is over: the next one's. A night made with no window (the read's time
        # was already over) is given the window of the first read that has one (deep review 2, item 71).
        night.new_block(left)
    t0 = now()
    night.day_left = lambda: hours.ticked_left_today(settings, hours.DAY, at + timedelta(seconds=now() - t0))
    counts = Counter(sites)
    stored = (await session.scalars(select(ReadGroup).where(
        ReadGroup.owner == owner, ReadGroup.group_key.in_(list(counts))))).all() if counts else []
    last = {r.group_key: r.last_requests for r in stored}
    last_boards = {r.group_key: r.last_boards for r in stored}
    ended = await _rested_lately(session, owner, at, [g for g in counts if is_system(g)]) if counts else set()
    if made:
        await _restore_floors(session, owner, night, list(counts))
    for group, n in counts.items():
        # A night that ended in a rest left a small count that says nothing of what the system can take: it plans the
        # next night as one never read (`DEFAULT_PAGES` a site), for the plan only (`Night.add` keeps last night's).
        if night.restarted:
            night.carried.setdefault(group, last.get(group, 0))
            night.carried_boards.setdefault(group, last_boards.get(group, 0))
        rested = group in ended
        night.expect(group, n, 0 if rested else last.get(group, 0), 0 if rested else last_boards.get(group, 0))
        night.last_by_group[group] = last.get(group, 0)
        night.sites_in[group] += n
    global ACTIVE
    ACTIVE = night
    return night


async def _rested_lately(session: AsyncSession, owner: str, at: datetime, keys: list[str]) -> set[str]:
    """The job-system groups among `keys` whose rest ended within the day before `at` (their `BrowserDomain` row under
    the group's key: `stopped_until` in the last 24 hours, and the stop a rest, `host_stops.is_rest`)."""
    from app.jobsearch.fetch import host_stops
    from app.jobsearch.models import BrowserDomain

    if not keys:
        return set()
    since = at.astimezone(UTC) - timedelta(days=1)
    rows = (await session.execute(select(BrowserDomain.domain, BrowserDomain.stopped_for, BrowserDomain.stopped_until)
                                  .where(BrowserDomain.owner == owner, BrowserDomain.domain.in_(keys),
                                         BrowserDomain.stopped_until.is_not(None)))).all()
    found = set()
    for domain, why, until in rows:
        if until is None:
            continue
        if until.tzinfo is None:
            until = until.replace(tzinfo=UTC)
        if until > since and host_stops.is_rest(why):
            found.add(domain)
    return found


def _pacer_of(group: str) -> Pacer:
    """The pacer a plain request to a job system's group waits on: the night's, else the group's floor alone."""
    if ACTIVE is not None and not _ONE_OFF.get():
        return ACTIVE.pacer(group)
    # no night, or a one-off try: the group's floor alone
    return _DEFAULT.setdefault(group, Pacer(floor_seconds(group)))


def slow_down(host: str, factor: float, most: float) -> float:
    """After a 429 from a job system's host: the whole system's gap is `factor` times longer for the rest of the night,
    never past `most` seconds (PRD 28.5: a 429 is a back-off). 0.0 for a host that is no job system's."""
    group = group_of_host(host)
    if not is_system(group):
        return 0.0
    floor = _pacer_of(group).slow(factor, most)
    _keep_floor(group, floor)
    return floor


#: The saves of a back-off that are in flight (kept so a task is not collected before it ends).
_SAVES: set["asyncio.Task[None]"] = set()
#: The longest back-off a 429 sets (`polite.MAX_RETRY_AFTER`): a stored time further off than this is not a back-off's.
BACK_OFF_MOST = 60.0


#: The engine fact that keeps a group's back-off past a restart: `backoff:<group>`, the moment its raised floor ends. It
#: is the plain back-off's own, never `ReadGroup.next_page_at`, which is the browser queue's next page (45 to 150
#: seconds ahead after every page load): reading that as a back-off raised the plain floor for the day (deep review 2,
#: item 22).
BACK_OFF_FACT = "backoff:"


def _keep_floor(group: str, floor: float) -> None:
    """Keep a back-off past a restart: the moment the group's raised floor ends is kept as an engine fact, and `begin`
    reads it back. Nothing is kept outside a running loop."""
    try:
        task = asyncio.get_running_loop().create_task(_save_floor(group, floor))
    except RuntimeError:
        return
    _SAVES.add(task)
    task.add_done_callback(_SAVES.discard)


async def _save_floor(group: str, floor: float) -> None:
    from app import db
    from app.jobsearch import facts
    from app.settings import settings

    until = datetime.now(UTC) + timedelta(seconds=floor)
    try:
        async with db.session_factory()() as session:
            current = _back_off_end(await facts.get(session, settings.owner, BACK_OFF_FACT + group))
            if current is None or current < until:
                await facts.put(session, settings.owner, BACK_OFF_FACT + group, until.isoformat())
            await session.commit()
    except Exception:
        log.debug("fetch: could not keep the back-off of %s", group, exc_info=True)


def _back_off_end(text: str | None) -> datetime | None:
    """The moment a stored back-off ends, or None for no fact or one that is not a time."""
    try:
        at = datetime.fromisoformat(text) if text else None
    except ValueError:
        return None
    return at.replace(tzinfo=UTC) if at is not None and at.tzinfo is None else at


async def _restore_floors(session: AsyncSession, owner: str, night: "Night", keys: list[str]) -> None:
    """After a restart: a group whose stored back-off (`BACK_OFF_FACT`) is still ahead (and no further than a back-off
    ever sets it) keeps its raised floor, and its next request waits it out from now."""
    from app.jobsearch import facts

    systems = [k for k in keys if is_system(k)]
    if not systems:
        return
    stored = await facts.get_many(session, owner, BACK_OFF_FACT)
    current = datetime.now(UTC)
    for domain in systems:
        until = _back_off_end(stored.get(BACK_OFF_FACT + domain))
        if until is None:
            continue
        left = (until - current).total_seconds()
        if 0 < left <= BACK_OFF_MOST:
            pacer = night.pacer(domain)
            pacer.floor = max(pacer.floor, left)
            pacer.last = now()


def _first_wait(group: str, pacer: Pacer, at: float) -> float:
    """The start spread of a group's first read: up to `START_WITHIN` seconds, or for a calm job system the rest of its
    own late start (`Night.offset`)."""
    night = ACTIVE
    if starts_late(group) and night is not None and night.end is not None and not _ONE_OFF.get():
        return max(night.offset(group) - (at - night.start_base), 0.0)
    if night is not None and night.spread and not _ONE_OFF.get():  # the moment `plain_slot_in` planned, not a new draw
        return _first_slot(night, group, pacer, at)
    return pacer.rng.uniform(0.0, START_WITHIN)


async def _learning_wait(group: str, host_pace: float, deadline: float | None) -> None:
    """A learning request's wait: the group's floor and the host's pace since learning's last request and since the
    night's last (read, never written). It moves nothing of the night's pacer, so the scan's plan and count stay."""
    mine = _LEARN.setdefault(group, Pacer(floor_seconds(group)))
    async with _pace_lock("pace:" + group + "#learn"):
        at = now()
        night = ACTIVE.pacers.get(group) if ACTIVE is not None and not _ONE_OFF.get() else None
        least = max(mine.floor, host_pace, night.floor if night is not None else 0.0)
        lasts = [p.last for p in (mine, night) if p is not None and p.last is not None]
        wait = max((least - (at - last) for last in lasts), default=0.0)
        cut = False
        if deadline is not None and wait > max(deadline - at, 0.0):
            cut = True
        if cut:  # the wait would reach the read's end: end the read now, not after sleeping to it
            raise TurnTimeUp(f"the read ran out of its time before the pace of {group} allowed a request")
        if wait > 0:
            async with time_box.waiting(f"the pace of {group}", "pace"):
                await sleep(wait)
        mine.last = now()


def plain_slot_in(group: str, host_pace: float = 0.0) -> float:
    """Seconds until the group's next plain request may go, as `pace_wait` plans it before its random draw: the
    gap's planned mean (never below the floor or `host_pace`) less the time since the group's last request. 0.0 for a
    group that is no job system's, or one not read plain yet. Reads only: it makes no pacer. The browser queue asks it
    so a code worker does not take an item that would sleep out the worker's wall at the pace (docs/PRD.md 28.5o)."""
    if not is_system(group):
        return 0.0
    night = ACTIVE if ACTIVE is not None and not _ONE_OFF.get() else None
    pacer = night.pacers.get(group) if night is not None else _DEFAULT.get(group)
    at = now()
    first = _first_slot(night, group, pacer, at) if night is not None and night.spread else 0.0
    if pacer is None or pacer.last is None:
        return first
    mean = pacer.mean_gap(at)
    gap = max(mean if mean is not None else 0.0, pacer.floor, host_pace)
    return max(gap - (at - pacer.last), first, 0.0)


#: The moment a group's first request of a visit is planned to go, so the slot runs out and does not begin again at each
#: ask: group -> (the night, when its last request was, the moment).
_FIRST_PLANS: dict[str, tuple[str, float | None, float]] = {}


def _first_slot(night: "Night", group: str, pacer: Pacer | None, at: float) -> float:
    """What `pace_wait` waits before a night's first request of a job system's group (a visit's start spread): the rest
    of a calm system's late start, else one draw within the start spread, planned once for the visit and shared with
    `_first_wait` (deep review 2, item 75)."""
    last = pacer.last if pacer is not None else None
    if pacer is not None and pacer.spread_done and last is None:
        return 0.0
    if last is not None and at - last < QUIET_SECONDS:
        return 0.0
    if starts_late(group) and night.end is not None:
        return max(night.offset(group) - (at - night.start_base), 0.0)
    plan = _FIRST_PLANS.get(group)
    if plan is None or plan[:2] != (night.key, last):
        draw = (pacer.rng if pacer is not None else night.rng).uniform(0.0, START_WITHIN)
        plan = _FIRST_PLANS[group] = (night.key, last, at + draw)
    return max(plan[2] - at, 0.0)


async def pace_wait(host: str, host_pace: float, *, held: bool = False, deadline: float | None = None,
                    learning: bool = False) -> None:
    """Before a plain request to `host`: for a job system's host, wait for its group (the group's pacer of the night
    being read, else the group's floor alone), never less than the host's own pace. The wait never runs past the
    read's `deadline` (a `now()` moment): a read out of time does not sleep on for a pace planned for a longer night,
    and does not send its request either: the wait cut by the deadline ends in `TurnTimeUp` (the fetcher's
    `TurnLate`)."""
    group = group_of_host(host)
    if not is_system(group):
        return
    if learning:  # learning keeps a pace of its own: the night's is never touched
        await _learning_wait(group, host_pace, deadline)
        return
    pacer = _pacer_of(group)
    async with _pace_lock("pace:" + group):
        at = now()
        gap = pacer.gap(at, host_pace, held=held)
        wait = gap - (at - pacer.last) if pacer.last is not None else 0.0
        visit = _lease(group).site or key_of(host)  # whose board this request is for
        if _NIGHTLY.get() and not _ONE_OFF.get():
            if (pacer.last is None and not pacer.spread_done) or (
                    pacer.last is not None and at - pacer.last >= QUIET_SECONDS):
                # a night's first read of this job system: spread over the first minutes, never at the stroke of the
                # hour with every other system's (the owner, 2026-11-27: not a scraper; found when each night's first
                # two requests went out 6 seconds apart at 01:00:00)
                wait = max(wait, _first_wait(group, pacer, at))
            elif pacer.last is not None and pacer.last_visit is not None and visit != pacer.last_visit:
                # from one employer's board to the next: a visit-like gap, never back to back
                wait = max(wait, natural.board_gap(pacer.rng, registry.natural_for(host)) - (at - pacer.last))
        mine = _LEARN.get(group)
        if mine is not None and mine.last is not None:  # learning's last request holds the scan its own gap too
            wait = max(wait, max(pacer.floor, host_pace) - (at - mine.last))
        pacer.last_visit = visit
        cut = False
        if deadline is not None and wait > max(deadline - at, 0.0):
            cut = True
        if wait > WAIT_SAY and traffic.allow(("pace_wait", group), 1, 3600.0):
            traffic.say("pace.wait", group=group, host=host, seconds=round(wait), holding_lease=holding(), cut=cut)
        if cut:
            # The pace cannot be kept before the read's end: end the read now instead of sleeping to the deadline
            # holding the group's turn (found 2026-12-04: one job system slept 4 h on its last request, every board
            # behind it waiting). A request sent now would go ahead of its gap, so nothing is sent and nothing is
            # counted as paced; the board goes on the next night.
            raise TurnTimeUp(f"the read ran out of its time before the pace of {group} allowed a request")
        if wait > 0:
            traffic.paced(host, wait)
            async with time_box.waiting(f"the pace of {group}", "pace"):
                await sleep(wait)
        pacer.last = now()
        pacer.took()


# --- the browser queue's group pace ----------------------------------------------------------------------------------


async def group_row(session: AsyncSession, owner: str, group: str) -> Any:
    """The stored pace of a group (made when there is none): `next_page_at` and the natural pace's counts."""
    from app.jobsearch.models import ReadGroup

    row = await session.scalar(select(ReadGroup).where(ReadGroup.owner == owner, ReadGroup.group_key == group))
    if row is None:
        row = ReadGroup(owner=owner, group_key=group)
        session.add(row)
        await session.flush()
    return row
