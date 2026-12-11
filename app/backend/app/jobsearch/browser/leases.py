"""Leases on the browser's items, and a session's run of the "Read in your browser" mission (see `browser/items.py`)."""

import asyncio
from collections import Counter
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch.browser import pace as browser_pace
from app.jobsearch.browser import reader as br
from app.jobsearch.browser.pace import (
    BLOCKED,
    CODE,
    DONE,
    EASY_APPLY,
    FAILED,
    FINISHED,
    FOUND,
    GONE,
    LEASE,
    LEASED,
    MAP,
    NO_RESULT,
    NOT_FOUND,
    PATHFINDER,
    READ,
    RUN_ITEMS,
    SCAN,
    SOURCE,
    STUCK,
    TEXT,
    TIMED_OUT,
    UNREADABLE,
    WAITING,
)
from app.jobsearch.fetch import fault
from app.jobsearch.missions import core as missions
from app.jobsearch.missions import record
from app.jobsearch.models import BrowserAttempt, BrowserItem, MissionRun, Opportunity
from app.jobsearch.profile import store as profile_store
from app.jobsearch.work import hours, queue
from app.textutil import squash
from app.timeutil import aware


async def held_count(session: AsyncSession, owner: str) -> int:
    """How many items workers hold now, read only: every leased item. One whose lease ran out is counted until the
    engine gives it back (`expire`: the minute tick, `work/housekeeping.py` `leases`). A reader's session can call it:
    the runner's GET does (`routes/runner.py`: `browser_drain_state`)."""
    return int(await session.scalar(select(func.count(BrowserItem.id)).where(
        BrowserItem.owner == owner, BrowserItem.state == LEASED)) or 0)


async def leased_count(session: AsyncSession, owner: str, now: datetime | None = None) -> int:
    """How many items workers hold now, once the leases that ran out are given back: what a drain's start waits for.
    It writes (`expire`), so only a writer's session calls it (`POST /agent/browser/drain`)."""
    await expire(session, owner, now or datetime.now(UTC))
    return await held_count(session, owner)


def _log(session: AsyncSession, row: BrowserItem, who: str | None, outcome: str, note: str | None,
         now: datetime) -> None:
    session.add(BrowserAttempt(owner=row.owner, item_id=row.id, kind=row.kind, session_id=who, at=now,
                               outcome=outcome, note=(note or None) and note[:2000]))


def _close_tab(sid: str | None) -> None:
    """The page browser's tab a session opened for an item it no longer holds is closed, at once: without it the tab
    waited for the idle sweep (up to about 16 minutes) and held its host's one tab. A code worker has no session tab.
    Runs as its own task (a tab closes outside the transaction); never raises. What the session's pace still owed for
    the item goes with it (`pace.forget_owed`): a later page reserves its own turn."""
    browser_pace.forget_owed(sid)
    if not sid or browser_pace.is_code(sid):
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    from app.jobsearch.browser import session_tools  # it imports this module

    # No register of these tasks (module state the night harness must know of): a pending task is held by the loop's
    # ready queue and then by what it awaits, until it ends.
    loop.create_task(session_tools.close_session(sid))


def _give_back(session: AsyncSession, row: BrowserItem, now: datetime, why: str) -> None:
    """An item its worker no longer holds goes back to the queue, logged as no result. The refresh leaves a leased item
    to its worker, so one that stopped being called for meanwhile (its role got its text, was sourced or left play)
    is dropped only by a look at the queue once it is waiting again: that is asked for here, since the return to
    waiting posts only the kind of session that may take it (the hook)."""
    from app.jobsearch.browser import handback  # it imports this module

    handback.note_tab_opened(str(row.id))  # a mark of a tab that would not open belongs to the try that has ended
    _log(session, row, row.leased_by, NO_RESULT, why, now)
    _close_tab(row.leased_by)
    row.state, row.leased_by, row.lease_until, row.due_by = WAITING, None, None, None
    row.next_at = max(aware(row.next_at) or now, now)
    queue.post(session, row.owner, queue.BROWSER_RECONCILE, [""], cause="leases.give_back")


#: How long a code-first worker's lease may be held with no turn of that worker before it is given back at once.
ORPHAN_AFTER = timedelta(seconds=60)

#: What a session's item that ran past its time box is handed back as, by kind.
TIMEOUT_RESULT = {SOURCE: NOT_FOUND, READ: UNREADABLE, SCAN: UNREADABLE}


async def _time_out(session: AsyncSession, row: BrowserItem, now: datetime) -> None:
    """A session's item ran past its time box: it is handed back for the session as timed out. A source or read item
    counts a try and is tried again after the owner's `unreadable_retry_hours` (after their `unreadable_tries` the role
    keeps the reason), as any `not_found`
    or `unreadable` is; a scan ends as it stands (what it handed in is kept) and comes back with the next scan. The
    session's run line says so."""
    from app.jobsearch.browser import handback  # it imports this module

    sid, result = row.leased_by, TIMEOUT_RESULT.get(row.kind, UNREADABLE)
    handback.note_tab_opened(str(row.id))  # as `_give_back`: a mark of a tab that would not open ends with the try
    _close_tab(sid)
    if row.kind == SCAN:
        state = DONE
    elif (until := await repeats_today(session, row, result, TIMED_OUT, now)) is not None:
        # the same failure twice in a day: no try, the first ticked hour of a later day
        state, row.next_at = WAITING, until
    else:
        state = await _retry(session, row, now)
        if state == STUCK and row.role_id is not None:
            role = await session.get(Opportunity, row.role_id)
            if role is not None:
                role.browser_note = TIMED_OUT
    _log(session, row, sid, result, TIMED_OUT, now)
    row.state, row.leased_by, row.lease_until, row.due_by = state, None, None, None
    row.last_result, row.last_note = result, TIMED_OUT
    if state == DONE:
        row.done_at = now
    entry = await _run_of(session, row.owner, sid) if sid else None
    if entry is not None:
        started = dict(entry.started or {})
        started["items"] = [*(started.get("items") or []), {
            "kind": row.kind, "result": result, "domain": row.domain, "blocked_at": None,
            "what": row.link or row.domain, "note": TIMED_OUT}][-RUN_ITEMS:]
        entry.started = started
        entry.summary = summary_words(started)


async def orphaned(session: AsyncSession, owner: str, now: datetime) -> list[BrowserItem]:
    """The leases a code-first worker holds while it is in no turn. A code-first worker's lease is heard from by the
    worker being in a turn at all: one whose worker is in none (its turn ended or was cut off without giving the item
    back) is given back now, not when its 10 minutes end, so its job system's other sites are not held for it. A
    lease taken a moment ago is the turn about to begin. A read: a reader's session may ask."""
    if not browser_pace.code_is_running(owner):
        return []
    from app.jobsearch.browser import items  # it imports this module

    held = (await session.scalars(select(BrowserItem).where(
        BrowserItem.owner == owner, BrowserItem.state == LEASED, BrowserItem.leased_by.like(f"{CODE}-%"),
        BrowserItem.lease_until >= now))).all()
    out = []
    for row in held:
        # the lease's own length (a saved-search read's is longer than `LEASE`, `items._saved_extra`)
        length = LEASE + await items._saved_extra(session, owner, row)
        ends = aware(row.lease_until) or now
        if ends < now + length - ORPHAN_AFTER and not browser_pace.code_in_turn(row.leased_by):
            out.append(row)
    return out


async def owed(session: AsyncSession, owner: str, now: datetime) -> bool:
    """Whether `expire` has an item to give back or hand back as timed out: one whose lease ran out or whose time box
    ran past, or a lease whose code worker is in no turn (`orphaned`). A read: a reader's session may ask."""
    mine = [BrowserItem.owner == owner, BrowserItem.state == LEASED]
    if await session.scalar(select(BrowserItem.id).where(
            *mine, or_(BrowserItem.lease_until < now, BrowserItem.due_by < now)).limit(1)) is not None:
        return True
    return bool(await orphaned(session, owner, now))


async def expire(session: AsyncSession, owner: str, now: datetime) -> int:
    """Return the items whose lease ran out (nothing was heard from their session for `LEASE`), and hand back those a
    live session held past their time box (`pace.timebox`, `_time_out`). Returns how many."""
    rows = (await session.scalars(select(BrowserItem).where(
        BrowserItem.owner == owner, BrowserItem.state == LEASED, BrowserItem.lease_until < now))).all()
    for row in rows:
        _give_back(session, row, now, "the lease ran out: nothing was heard from the session for 10 minutes")
    for row in await orphaned(session, owner, now):
        _give_back(session, row, now, "its code worker was no longer working on it")
        rows = [*rows, row]
    late = (await session.scalars(select(BrowserItem).where(
        BrowserItem.owner == owner, BrowserItem.state == LEASED, BrowserItem.due_by < now))).all()
    for row in late:
        await _time_out(session, row, now)
    if rows or late:
        await session.flush()
    return len(rows) + len(late)


async def _held_item(session: AsyncSession, owner: str, sid: str) -> BrowserItem | None:
    return await session.scalar(select(BrowserItem).where(
        BrowserItem.owner == owner, BrowserItem.state == LEASED, BrowserItem.leased_by == sid).limit(1))


async def holds_item(session: AsyncSession, owner: str, sid: str) -> bool:
    """Whether this session holds an item now (an app stop lets it finish that item first)."""
    return await _held_item(session, owner, sid) is not None


async def _run_of(session: AsyncSession, owner: str, sid: str) -> MissionRun | None:
    for entry in await br.open_runs(session, owner):
        if (entry.started or {}).get("session_id") == sid:
            return entry
    return None


async def touch(session: AsyncSession, owner: str, now: datetime | None = None) -> tuple[BrowserItem | None,
                                                                                          MissionRun | None]:
    """A call of the session: its lease and its run's last call are renewed. Returns the item it holds and its run."""
    now = now or datetime.now(UTC)
    sid = browser_pace._asker()
    row = await _held_item(session, owner, sid)
    if row is not None:
        row.lease_until = now + LEASE
    entry = await _run_of(session, owner, sid)
    if entry is not None:
        entry.started = {**(entry.started or {}), "last_call": now.isoformat()}
    await session.flush()
    return row, entry


#: What a run says when its session ended while it held an item (the item is tried again; nothing went wrong in it).
ENDED_READING = "The session ended while reading; the item went back and is tried again"


async def release_session(session: AsyncSession, owner: str, sid: str, why: str,
                          now: datetime | None = None, end_note: str = "") -> int:
    """A session ended (or was ended): what it held goes back at once, and its run is closed. Returns how many items.
    A session that held nothing closes its run with `end_note` (none by default: it ended as it was)."""
    now = now or datetime.now(UTC)
    rows = (await session.scalars(select(BrowserItem).where(
        BrowserItem.owner == owner, BrowserItem.state == LEASED, BrowserItem.leased_by == sid))).all()
    for row in rows:
        _give_back(session, row, now, why)
    entry = await _run_of(session, owner, sid)
    if entry is not None:
        end_run(entry, now, f"{ENDED_READING} ({why})." if rows else end_note)
    await session.flush()
    return len(rows)


async def release_all_untried(session: AsyncSession, owner: str, now: datetime | None = None) -> int:
    """The app is stopping: every item a worker holds goes back to waiting at once, untried. No attempt row is written,
    no try is counted, no refusal, and the item's time is as it was; the sessions' runs end. A session still alive
    finds it holds nothing (and is told the app is restarting); the lanes end it a moment later. Returns how many."""
    now = now or datetime.now(UTC)
    rows = (await session.scalars(select(BrowserItem).where(
        BrowserItem.owner == owner, BrowserItem.state == LEASED))).all()
    from app.jobsearch.browser import handback  # it imports this module

    sessions: set[str] = set()
    for row in rows:
        handback.note_tab_opened(str(row.id))  # as `_give_back`: the item goes back with no mark of the last try
        if row.leased_by and not browser_pace.is_code(row.leased_by):
            sessions.add(row.leased_by)
            _close_tab(row.leased_by)
        row.state, row.leased_by, row.lease_until, row.due_by = WAITING, None, None, None
    for sid in sessions:
        entry = await _run_of(session, owner, sid)
        if entry is not None:
            end_run(entry, now, "The app stopped: the item the session held went back untried.")
    await session.flush()
    return len(rows)


async def session_run(session: AsyncSession, owner: str, sid: str, now: datetime) -> MissionRun:
    """The session's run of the "Read in your browser" mission: open from its first item to its end."""
    entry = await _run_of(session, owner, sid)
    if entry is not None:
        return entry
    learning = browser_pace.worker_of(sid) == PATHFINDER
    return await missions.open_run(
        session, owner, record.BROWSER, started_by=br.BY, at=now,
        summary="Mapping sites in your browser." if learning else "Working in your browser.",
        started={"browser": True, "mode": br.LEARN if learning else br.READ, "session_id": sid,
                 "last_call": now.isoformat(), "handed": 0, "new": 0, "by_site": {}, "portals": {}, "by_portal": {},
                 "learned": {}, "items": [], "runbooks_sent": []})


def tally(held: dict | None, whose: fault.Whose | None) -> dict[str, int]:
    """The run's tally of failed pages by whose fault they were (`fault_tally` in its numbers, as the night's read keeps
    it): what it held, and one more for `whose`; unchanged when no page failed."""
    counted = {k: int(v) for k, v in (held or {}).items()}
    if whose is not None:
        counted[whose.value] = counted.get(whose.value, 0) + 1
    return counted


def summary_words(started: dict) -> str:
    """What a run did, item by item, in a few sentences for the owner: "Sourced 3 roles (1 Easy Apply). Read the whole
    text of 2 postings. Couldn't find the original posting of 1 role: no posting on the employer's site. Scanned
    Example Jobs: handed in 23 postings, 5 new. board.example.test blocked the browser (showed a CAPTCHA); it rests
    for an hour." Never "no postings" when roles were sourced."""
    items = started.get("items") or []
    count = Counter((i.get("kind"), i.get("result")) for i in items)

    def notes(kind: str, result: str) -> str:
        whys = list(dict.fromkeys((i.get("note") or "").rstrip(". ") for i in items
                                  if i.get("kind") == kind and i.get("result") == result and i.get("note")))
        return (": " + "; ".join(whys[:3])) if whys else ""

    words = []
    sourced = count[(SOURCE, FOUND)] + count[(SOURCE, EASY_APPLY)]
    if sourced:
        easy = count[(SOURCE, EASY_APPLY)]
        words.append(f"Sourced {browser_pace._plural(sourced, 'role')}" + (f" ({easy} Easy Apply)" if easy else "")
                     + ".")
    if count[(READ, TEXT)]:
        words.append(f"Read the whole text of {browser_pace._plural(count[(READ, TEXT)], 'posting')}.")
    gone = count[(SOURCE, GONE)] + count[(READ, GONE)]
    if gone:
        words.append(f"{browser_pace._plural(gone, 'posting')} had been taken down; "
                     f"{'its role' if gone == 1 else 'their roles'} ended.")
    if count[(SOURCE, NOT_FOUND)]:
        words.append(f"Couldn't find the original posting of {browser_pace._plural(count[(SOURCE, NOT_FOUND)], 'role')}"
                     f"{notes(SOURCE, NOT_FOUND)}.")
    if count[(READ, UNREADABLE)]:
        words.append(f"Couldn't read {browser_pace._plural(count[(READ, UNREADABLE)], 'posting')} in full"
                     f"{notes(READ, UNREADABLE)}.")
    for i in items:
        what, why = i.get("what") or i.get("domain"), (i.get("note") or "").rstrip(". ")
        if i.get("kind") == SCAN and i.get("result") == FINISHED:
            words.append(f"Scanned {what}.")
        elif i.get("kind") == SCAN and i.get("result") == FAILED:
            words.append(f"{what}'s runbook didn't fit: {why}; it will be mapped again.")
        elif i.get("kind") == SCAN and i.get("result") == UNREADABLE:  # a scan that ran past its time box
            words.append(f"Scanning {what} ran past its time box; what it handed in is kept, and it is scanned again "
                         "with the next scan.")
        elif i.get("kind") == MAP and i.get("result") == FINISHED:
            words.append(f"Mapped {what}.")
        elif i.get("kind") == MAP and i.get("result") == FAILED:
            words.append(f"Couldn't map {what}: {why}.")
    handed, new = int(started.get("handed") or 0), int(started.get("new") or 0)
    if handed:
        words.append(f"Handed in {browser_pace._plural(handed, 'posting')}, {new} new.")
    blocked: dict[str, tuple[str, str | None]] = {}
    for i in items:
        if i.get("result") == BLOCKED:
            blocked.setdefault(i.get("blocked_at") or i.get("domain") or "a site",
                               ((i.get("note") or "").rstrip(". "), i.get("whose")))
    for where_, (why, whose) in blocked.items():
        if whose == fault.Whose.SITE_LIMITED:  # the site asked for a slow-down: it is no block (`fault.judge`)
            words.append(f"{where_} asked the browser to slow down ({why}); it rests a while." if why else
                         f"{where_} asked the browser to slow down; it rests a while.")
        else:
            words.append(f"{where_} blocked the browser ({why}); it rests a while." if why else
                         f"{where_} blocked the browser; it rests a while.")
    return " ".join(words) or "Handed back nothing."


def end_run(entry: MissionRun, now: datetime, note: str = "") -> None:
    """Close a session's run with its line. Done when it handed anything back, or nothing went wrong; failed when it
    handed nothing back and ended with a `note` (it went quiet, was paused, the app restarted)."""
    if entry.outcome != "running":
        return
    started = dict(entry.started or {})
    did = bool(started.get("items")) or int(started.get("handed") or 0) > 0
    entry.outcome = "done" if did or not note else "failed"
    entry.ended_at = now
    entry.summary = (summary_words(started) + (f" {note}" if note else "")).strip()
    entry.started = started


#: Why a session's items go back when its run is closed for silence.
SILENT = "the session stopped without a word"

#: What the run of a session that went silent says, whether or not it held an item.
SILENCE_NOTE = "The session stopped without saying it was done."


def _silent(entry: MissionRun, now: datetime) -> bool:
    """Whether a session's run is still open and no call has touched it for three leases."""
    started = entry.started or {}
    if entry.outcome != "running" or not started.get("browser"):
        return False
    last = aware(datetime.fromisoformat(started["last_call"])) if started.get("last_call") else aware(entry.started_at)
    return last is not None and now - last >= 3 * LEASE


async def settle_run(session: AsyncSession, entry: MissionRun, now: datetime | None = None) -> bool:
    """A run no call has touched for three leases ended without the session saying so (the computer slept, the session
    was cut off): what it held goes back and it is closed with what it had. Returns whether it closed."""
    now = now or datetime.now(UTC)
    if not _silent(entry, now):
        return False
    sid = (entry.started or {}).get("session_id")
    if sid:
        await release_session(session, entry.owner, sid, SILENT, now, end_note=SILENCE_NOTE)
    end_run(entry, now, SILENCE_NOTE)
    return True


async def run_as_read(session: AsyncSession, entry: MissionRun, now: datetime | None = None) -> bool:
    """What `settle_run` would leave on the run, for a read of the missions: `entry` is a copy that is in no session
    (`missions.shown`), closed here in the same words. Nothing the session held is given back and no row is written;
    `settle_run` does that in the schedule pass. Returns whether it closed."""
    now = now or datetime.now(UTC)
    if not _silent(entry, now):
        return False
    sid = (entry.started or {}).get("session_id")
    if sid:
        held = int(await session.scalar(select(func.count(BrowserItem.id)).where(
            BrowserItem.owner == entry.owner, BrowserItem.state == LEASED, BrowserItem.leased_by == sid)) or 0)
        end_run(entry, now, f"{ENDED_READING} ({SILENT})." if held else SILENCE_NOTE)
    end_run(entry, now, SILENCE_NOTE)
    return True


async def _timed_out_last(session: AsyncSession, owner: str, sid: str) -> bool:
    """Whether the last thing that came of this session's work was an item timed out for it."""
    note = await session.scalar(select(BrowserAttempt.note).where(
        BrowserAttempt.owner == owner, BrowserAttempt.session_id == sid).order_by(BrowserAttempt.at.desc()).limit(1))
    return note == TIMED_OUT


async def _retry(session: AsyncSession, row: BrowserItem, now: datetime) -> str:
    """A try that found nothing: the item waits the owner's `unreadable_retry_hours`, or after their `unreadable_tries`
    tries it is stuck (the role keeps the reason). The app's code tries it first again when it comes back. Returns the
    item's state."""
    owners = (await profile_store.current(session, row.owner)).settings
    row.tries = (row.tries or 0) + 1
    row.code_at = None
    if row.tries >= owners.unreadable_tries and row.kind != MAP:
        row.state = STUCK
    else:
        row.state, row.next_at = WAITING, now + timedelta(hours=owners.unreadable_retry_hours)
    return row.state


async def repeats_today(session: AsyncSession, row: BrowserItem, result: str, note: str | None,
                          now: datetime) -> datetime | None:
    """When the item is to be offered again, if the failure it is handed back with is the second of the same way in one
    day, else None: its last attempt (a give-back or a pass to a session is no attempt) was the same outcome with the
    same words, on the same owner's calendar day (`hours.day_of`). The item then waits for the first ticked hour of the
    Read in your browser grid (Follow up's for a Followup needed role's item, `takeable.grid_of_item`) on a later day
    (`hours.later_day_tick`) and uses no try (the owner, 2026-11-24: "Once
    walls start to go up, we should avoid spending cycles beaitng our head against the desk"). A different outcome or
    other words the second time is a new failure and goes the usual way. Only a failure of a kind that is tried again
    counts (`not_found`, `unreadable`, `failed`); the caller asks before it logs the attempt at hand."""
    if result not in (NOT_FOUND, UNREADABLE, FAILED):
        return None
    last = (await session.execute(select(BrowserAttempt.outcome, BrowserAttempt.note, BrowserAttempt.at).where(
        BrowserAttempt.item_id == row.id, BrowserAttempt.outcome != NO_RESULT).order_by(
        BrowserAttempt.at.desc()).limit(1))).first()
    if last is None or last.outcome != result or squash(last.note) != squash(note) or not squash(note):
        return None
    settings = (await profile_store.current(session, row.owner)).settings
    if hours.day_of(aware(last.at)) != hours.day_of(now):
        return None
    from app.jobsearch.browser import takeable  # it reads the leases' pace, which this module shares

    return hours.later_day_tick(settings, takeable.grid_of_item(bool(row.code_only)), now)
