"""The app claims the exact item it hands a runner (docs/PRD.md path 47, step 1).

Before, the answer to "what next?" was a kind of session ("titles", "parser"); the session then asked for its work
again and could find none, or the work another session was just handed. Now the ask that names a kind also claims the
items for it, in the same transaction: a row in `js_hand_outs` (the kind, the item ids, the runner, a lease), decided
one at a time for a kind (`lock`, a try-lock: an ask whose kind is being claimed by another is told nothing now, it
never waits). While the claim is untaken, no other ask or take-next call is handed those items (`held`). The runner
starts the session with the claim's id (`X-Claim`), the session's own take-next call takes the claim (`take`) and gets
exactly those items, and from then on the item's own lease or state holds it, as it always did. A claim nobody takes
lapses with its lease (`LEASE`), and the app's housekeeping removes the rows (`housekeeping.py`).

A batch a session has been handed is also leased on the row it was handed from (`lease`, `leased`, `session_took`), so
two sessions asking at once are handed disjoint batches (`lock_holder`): the one-off tagging job's roles use it.

The kinds that lease what they hand out (the analyst, the employer researcher, the Coach, the mail reader) take it the
same way, and the ledger runs that protocol (`take_next`): a kind says what is free (`Line.free`, the same list its ask
is answered from), its table and what a row must still satisfy to be taken (`Line.model`, `Line.where`), and what
taking and giving up on it mean, and the ledger owns the rest: the one-at-a-time decision, the claim's items first,
the lock on the rows it takes (`as_read.lock`: one order for every kind), the count of times an item was taken and
never answered (`MAX_CLAIMS`), and the batch.
"""
import uuid
from collections.abc import Awaitable, Callable, Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import db, night_log, program
from app import settings as app_settings
from app.jobsearch import as_read
from app.jobsearch.models import BrowserItem, HandOut
from app.jobsearch.states import BrowserState
from app.jobsearch.work import queue

#: The kinds of session a claim is for, as `work.py` names them (the answer to an ask).
PARSER, CHECKER, GAPS, SEARCH, TITLES, ANALYSIS, RESEARCHER, SITE, SEAT, COACH, MAIL = (
    "parser", "checker", "gaps", "search", "titles", "analysis", "researcher", "site", "seat", "coach", "mail")
#: The browser's two kinds (step 2): the items are the browser queue's rows, the first of them the item the session is
#: handed first, and the domain it is on is held for the session.
BROWSER_READER, PATHFINDER = "browser_reader", "pathfinder"
BROWSER_KINDS = (BROWSER_READER, PATHFINDER)

#: How long a session has to take what was claimed for it before the items are free for another ask.
LEASE = timedelta(minutes=2)
#: How long a site claim a session has taken keeps its project from every other session after the last word heard from
#: that session (`take` and each `alive` set it): a session that says nothing for this long is taken for gone, so a
#: crashed one never blocks a project for good. A word of `ended` lets it go at once (docs/PRD.md 47.4).
TAKEN_HOLD = timedelta(minutes=5)
#: How many times a session may take an item and never answer it before the kind gives up on it (`take_next`).
MAX_CLAIMS = 3
#: How long the rows are kept after they lapse, or after the session took them (for a look at what happened).
KEEP_LAPSED = timedelta(hours=1)
KEEP_TAKEN = timedelta(days=1)
#: What `end_taken` sets a session's hold to: a time long past, so a word the session sends late (a resent `alive`)
#: can tell a hold that was let go from one that lapsed while the session was unheard (`renew_taken`).
ENDED = datetime(1970, 1, 1, tzinfo=UTC)


def _now(now: datetime | None) -> datetime:
    return now or datetime.now(UTC)


def _id(raw: object) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(raw))
    except ValueError:
        return None


def _key(owner: str, kind: str) -> str:
    return f"hand-out:{owner}:{kind}"


async def lock(session: AsyncSession, owner: str, kind: str) -> bool:
    """Decide the claims of this kind one at a time, until the transaction ends. False when another transaction is
    deciding them now: the caller hands out nothing of the kind this time, and does not wait (the ask never queues)."""
    program.require("engine")
    return await db.transaction_lock(session, _key(owner, kind), wait=0)


async def decide(session: AsyncSession, owner: str, kind: str) -> bool:
    """`lock` for a session's own take-next call, which waits for it (up to the lock wait, `db.transaction_lock`): an
    ask that is claiming this kind now has committed before the session decides what it takes, so the two never choose
    one item side by side. False when the ask held it past the wait: the session takes nothing this turn, and asks
    again."""
    program.require("engine")
    return await db.transaction_lock(session, _key(owner, kind))


async def held(session: AsyncSession, owner: str, kind: str, now: datetime | None = None) -> set[str]:
    """The ids of this kind claimed for a session that has not taken them yet, within their lease: not for another ask
    or take-next call."""
    rows = await session.scalars(select(HandOut.items).where(
        HandOut.owner == owner, HandOut.kind == kind, HandOut.session_id.is_(None), HandOut.lease_until > _now(now)))
    return {str(i) for items in rows for i in items}


async def held_uuids(session: AsyncSession, owner: str, kind: str, now: datetime | None = None) -> set[uuid.UUID]:
    """`held`, for kinds whose items are rows with a uuid."""
    return {k for i in await held(session, owner, kind, now) if (k := _id(i)) is not None}


async def held_of_kinds(session: AsyncSession, owner: str, kinds: Iterable[str],
                        now: datetime | None = None) -> set[uuid.UUID]:
    """`held_uuids` for several kinds at once, in one statement."""
    rows = await session.scalars(select(HandOut.items).where(
        HandOut.owner == owner, HandOut.kind.in_(list(kinds)), HandOut.session_id.is_(None),
        HandOut.lease_until > _now(now)))
    return {k for items in rows for i in items if (k := _id(i)) is not None}


def claimed_first[T](found: Iterable[T], mine: Collection[object], key: Callable[[T], object] = lambda x: x) -> list[T]:
    """`found` with the items claimed for the caller (`mine`: the ids `take` gave back) first and the rest after them,
    each in its own order: the one place a kind's `free` puts a session's own claim ahead of an older item. Ids are told
    apart as text, as a claim keeps them; `key` names the id of an item that is not one."""
    keep = {str(m) for m in mine}
    found = list(found)
    return [i for i in found if str(key(i)) in keep] + [i for i in found if str(key(i)) not in keep]


async def pending(session: AsyncSession, owner: str, runner: str | None,
                  now: datetime | None = None) -> HandOut | None:
    """The claim made for this runner (by the dispatcher, or by its own earlier ask) that no session has taken, within
    its lease: the oldest. The fallback check-in is answered with it, so a command that was lost on the way never
    strands the work (docs/PRD.md 47.3)."""
    if not runner:
        return None
    return await session.scalar(select(HandOut).where(
        HandOut.owner == owner, HandOut.runner == runner[:80], HandOut.session_id.is_(None),
        HandOut.lease_until > _now(now)).order_by(HandOut.created_at).limit(1))


async def runners_waiting(session: AsyncSession, owner: str, now: datetime | None = None) -> set[str]:
    """The runners a claim was made for that has not been taken within its lease: they have been told something and
    are not asked again until it is taken or lapses."""
    rows = await session.scalars(select(HandOut.runner).where(
        HandOut.owner == owner, HandOut.runner.is_not(None), HandOut.session_id.is_(None),
        HandOut.lease_until > _now(now)))
    return {r for r in rows if r}


async def held_taken(session: AsyncSession, owner: str, kind: str, now: datetime | None = None,
                     *, except_session: str | None = None) -> set[str]:
    """The ids of this kind a session has taken and still holds: its hold has not lapsed (`TAKEN_HOLD`), so the
    session is taken for alive. Not another session's, except `except_session`'s own."""
    query = select(HandOut.items).where(
        HandOut.owner == owner, HandOut.kind == kind, HandOut.session_id.is_not(None),
        HandOut.lease_until > _now(now))
    if except_session:
        query = query.where(HandOut.session_id != except_session[:80])
    return {str(i) for items in await session.scalars(query) for i in items}


async def held_taken_uuids(session: AsyncSession, owner: str, kind: str, now: datetime | None = None,
                           *, except_session: str | None = None) -> set[uuid.UUID]:
    """`held_taken`, for kinds whose items are rows with a uuid."""
    return {k for i in await held_taken(session, owner, kind, now, except_session=except_session)
            if (k := _id(i)) is not None}


async def renew_taken(session: AsyncSession, owner: str, kind: str, session_id: str,
                      now: datetime | None = None) -> None:
    """The session said it is alive: what it took stays its own for another `TAKEN_HOLD`. A hold that lapsed while the
    session was unheard (the engine restarted, the PC slept) is taken up again too, unless another live session has
    taken that item since: then it stays lapsed."""
    moment = _now(now)
    key = session_id[:80]
    rows = (await session.scalars(select(HandOut).where(
        HandOut.owner == owner, HandOut.kind == kind, HandOut.session_id == key))).all()
    if not rows:
        return
    others = await held_taken(session, owner, kind, moment, except_session=key)
    with queue.exempt("the hold of a taken claim is read as it is: nothing becomes available"):
        for row in rows:
            if row.lease_until == ENDED:
                continue  # the session ended and let this go: a late word does not take it back
            if row.lease_until > moment or not others.intersection(str(i) for i in row.items):
                row.lease_until = moment + TAKEN_HOLD
        await session.flush()


async def end_taken(session: AsyncSession, owner: str, kind: str, session_id: str,
                    now: datetime | None = None) -> bool:
    """The session ended: what it took is free for the next ask at once. True when it held something."""
    moment = _now(now)
    done = await session.execute(update(HandOut).where(
        HandOut.owner == owner, HandOut.kind == kind, HandOut.session_id == session_id[:80],
        HandOut.lease_until > moment).values(lease_until=ENDED))
    freed = bool(done.rowcount)  # pyright: ignore[reportAttributeAccessIssue]
    if freed:  # work of the kind is waiting for a session again
        queue.post(session, owner, queue.ready(kind), [""], cause="core:hand_outs.end_taken")
        queue.post(session, owner, queue.POOL_OWED, [""], cause="core:hand_outs.end_taken")
    else:  # nothing to free: the write is still answered, as `release` does
        queue.post(session, owner, queue.POOL_OWED, [], cause="core:hand_outs.end_taken")
    return freed


async def release(session: AsyncSession, owner: str, claim_id: object) -> bool:
    """Give back a claim nobody took (its command did not reach the runner): the items are free for the next ask at
    once, not when the lease lapses. A claim a session has taken stays."""
    key = _id(claim_id)
    if key is None:
        return False
    gone = await session.execute(delete(HandOut).where(
        HandOut.id == key, HandOut.owner == owner, HandOut.session_id.is_(None)).returning(HandOut.kind))
    kinds = list(gone.scalars())
    # The items are free again at once: work of that kind is waiting for a session.
    for kind in kinds:
        queue.post(session, owner, queue.ready(kind), [""], cause="core:hand_outs.release")
    queue.post(session, owner, queue.POOL_OWED, [""] if kinds else [], cause="core:hand_outs.release")
    return bool(kinds)


async def claim(session: AsyncSession, owner: str, kind: str, ids: Iterable[object], runner: str | None = None,
                now: datetime | None = None) -> HandOut | None:
    """Claim `ids` (the items in the order they would be handed) for the runner that asked, and flush: the claim and the
    answer are one transaction. None when the kind is being claimed by another ask now (`lock`) or `ids` is empty. The
    caller has taken `lock` and read `held` before it chose the ids."""
    ids = [str(i) for i in ids]
    moment = _now(now)
    if app_settings.settings.debug and ids:  # before the held items are dropped: the line names the attempt
        await _note_double_claim(session, owner, kind, ids, runner, moment)
    if kind in BROWSER_KINDS and ids:
        ids = await _not_held(session, owner, ids, moment)
    if not ids:
        return None
    row = HandOut(owner=owner, kind=kind, items=ids, runner=runner[:80] if runner else None,
                  created_at=moment, lease_until=moment + LEASE)
    session.add(row)
    await session.flush()
    return row


async def _not_held(session: AsyncSession, owner: str, ids: list[str], moment: datetime) -> list[str]:
    """`ids` less the browser items another claim already names (a claim no session has taken, within its lease) and
    the ones a worker holds leased: the claim is made under the kind's lock, but the walk that chose the items read
    before it, the lock is the kind's own while both browser kinds share the items, and another ask, a session or the
    code worker may have taken one since. A session started for a held item finds nothing and ends empty (the owner,
    2026-12-08, bug hunt; docs/PRD.md 47.2)."""
    keys = {k: i for i in ids if (k := _id(i)) is not None}
    held = {str(i) for i in await held_of_kinds(session, owner, BROWSER_KINDS, moment)}
    leased = {str(i) for i in (await session.scalars(select(BrowserItem.id).where(
        BrowserItem.id.in_(list(keys)), BrowserItem.state == BrowserState.LEASED))).all()} if keys else set()
    return [i for i in ids if i not in held and i not in leased]


#: How far back a claim a session already took still counts as "another claim names the item" in the debug line.
DOUBLE_LOOKBACK = timedelta(minutes=10)


async def _note_double_claim(session: AsyncSession, owner: str, kind: str, ids: list[str], runner: str | None,
                             moment: datetime) -> None:
    """Debug mode only, log only (it changes nothing and never raises): one night line per claim, live or taken a
    moment ago, that already names an item this claim names, with both claims' ids, creation times, runners and kinds
    and the shared item ids. It is how a double claim of one item is found (the protocol makes one impossible). An item
    of the browser's kinds that the earlier claim no longer holds (returned by a pace return or a code hold, handed
    back, settled: it is not leased) is claimed afresh as it should be, and is no double claim (2026-12-06). It runs
    before `_not_held` drops the held browser items (2.58.5), so the line names the path that tried a double claim,
    which the claim then leaves out."""
    try:
        others = (await session.execute(select(HandOut).where(
            HandOut.owner == owner, HandOut.created_at > moment - DOUBLE_LOOKBACK,
            (HandOut.session_id.is_not(None)) | (HandOut.lease_until > moment)))).scalars().all()
        for other in others:
            shared = sorted(set(map(str, other.items)) & set(ids))
            if other.kind != kind and not (other.kind in BROWSER_KINDS and kind in BROWSER_KINDS):
                continue  # another kind's claim names its own items: the ids of two kinds are not one item
            if other.kind == SITE and other.lease_until <= moment:
                continue  # a taken site claim whose hold lapsed no longer holds its project
            if shared and other.session_id is not None and other.kind in BROWSER_KINDS:
                keys = [k for k in map(_id, shared) if k is not None]
                leased = {str(i) for i in (await session.scalars(select(BrowserItem.id).where(
                    BrowserItem.id.in_(keys), BrowserItem.state == BrowserState.LEASED))).all()}
                shared = [i for i in shared if i in leased]
            if shared:
                night_log.emit(
                    "claims", "double", other=str(other.id), other_created=_stamp(other.created_at),
                    other_runner=other.runner or "-", other_kind=other.kind,
                    other_state="taken" if other.session_id else "live", other_taken_at=_stamp(other.taken_at),
                    other_lease_until=_stamp(other.lease_until), kind=kind, runner=runner or "-",
                    now=_stamp(moment), items=",".join(shared))
    except Exception:  # a log that fails says nothing
        return


def _stamp(at: datetime | None) -> str:
    return at.isoformat() if at else "-"


async def take(session: AsyncSession, owner: str, kind: str, claim_id: object, session_id: str | None,
               now: datetime | None = None) -> list[str] | None:
    """The session's own take-next call: the items claimed for it (the call named the claim, `X-Claim`), now taken by
    this session; None when it names none, the claim is another kind's, another session has it, or it has lapsed and
    was claimed afresh (the caller then takes what is free, never what another holds). The same session may ask again
    and is told the same items."""
    key = _id(claim_id)
    if key is None:
        return None
    moment = _now(now)
    row = await session.scalar(select(HandOut).where(HandOut.id == key, HandOut.owner == owner, HandOut.kind == kind))
    if row is None:
        return None
    if row.session_id is not None:
        return list(row.items) if row.session_id == (session_id or "")[:80] else None
    lapsed = await session.scalar(select(HandOut.id).where(HandOut.id == key, HandOut.lease_until <= moment))
    if lapsed is not None:
        return None  # lapsed untaken: the items may be claimed afresh; the housekeeping tidies the row (`expire`)
    row.session_id, row.taken_at = (session_id or "")[:80] or "-", moment
    if kind == SITE:  # a taken site claim holds its project while the session lives (`TAKEN_HOLD`)
        row.lease_until = moment + TAKEN_HOLD
    await session.flush()
    return list(row.items)


@dataclass(frozen=True)
class Line[Row]:
    """What a kind that leases its items says of its own waiting work, for `take_next`. The kind keeps its table and
    its lease; the ledger keeps the protocol."""

    #: The kind's `free` (`session_kinds`): `free(session, owner, now, *, mine) -> ids`, what a session could take now
    #: in the order it would be handed, the caller's own claim (`mine`) first. The one list the ask is answered from.
    free: Callable[..., Awaitable[list]]
    #: The kind's table: the ledger locks the rows of the ids it takes from it, for the one that takes them, in id order
    #: (`as_read.lock`); one another transaction has locked, or that no longer satisfies `where`, is left out.
    model: type[Any]
    #: Make the row this session's (its lease, its count). False when it turned out not to be takeable after all.
    take: Callable[[AsyncSession, Row, datetime], Awaitable[bool]]
    #: `where(now) -> conditions`: what a row must still satisfy, as the database judges it on the locked row, to be
    #: taken (waiting, and not claimed or leased at `now`). None: any row of the ids.
    where: Callable[[datetime], Sequence[ColumnElement[bool]]] | None = None
    #: How many times a session took the row and never answered it, and what giving up on a row taken `MAX_CLAIMS` times
    #: means (failed, filed or dropped). A kind that does not count, because its own time fails what nobody answers (a
    #: Find Gaps job), leaves both out.
    taken: Callable[[Row], int] | None = None
    give_up: Callable[[AsyncSession, Row], Awaitable[None]] | None = None


async def _anything_free[Row](session: AsyncSession, owner: str, lines: Sequence[Line[Row]], now: datetime) -> bool:
    """Whether any of the lines has an item to take, read with no lock (`take_next`'s first look)."""
    for line in lines:
        if await line.free(session, owner, now, mine=()):
            return True
    return False


async def take_next[Row](session: AsyncSession, owner: str, kind: str, lines: Sequence[Line[Row]], *, now: datetime,
                         session_id: str | None, claim: str | None, batch: int = 1) -> list[Row]:
    """The session's own take-next call for a kind that leases its items: up to `batch` rows from the first of `lines`
    that has any, the ones claimed for this session (`claim`, `take`) first, never one claimed for another session, and
    none while another transaction is deciding (the kind's ask, `decide`): empty then, and the session asks again.
    Sessions that ask at the same moment get different rows. A row taken `MAX_CLAIMS` times and never answered is given
    up on instead of handed over again. Decided one at a time, under the kind's turn
    (`decide`); each row taken is read again under its `where` (`as_read.lock`), so a row another call took first is
    not taken twice. The caller commits.

    A call that names no claim first reads what is free, and answers empty at once when no line has anything: an empty
    poll then does not take the kind's turn. It only ever answers empty
    there, never takes: when something is free the call goes on exactly as below and reads `free` again under the
    turn, the one list the decision is made from (what the other sessions hold now, the one-role-a-site rule). A call
    that names a claim always takes the turn, for `take` must run."""
    if not claim and not await _anything_free(session, owner, lines, now):
        return []
    if not await decide(session, owner, kind):
        return []
    taken = await take(session, owner, kind, claim, session_id, now) if claim else None
    mine = {k for i in taken or [] if (k := _id(i)) is not None}
    for line in lines:
        out: list[Row] = []
        passed: set[object] = set()
        while len(out) < batch:
            ids = [i for i in await line.free(session, owner, now, mine=mine) if i not in passed][: batch - len(out)]
            if not ids:
                break
            rows = (await as_read.lock(session, line.model, ids,
                                       where=line.where(now) if line.where else ())).rows
            for i in ids:
                passed.add(i)
                if (row := rows.get(i)) is None:
                    continue
                if line.taken is not None and line.give_up is not None and line.taken(row) >= MAX_CLAIMS:
                    await line.give_up(session, row)
                elif await line.take(session, row, now):
                    out.append(row)
        await session.flush()
        if out:
            return out
    return []


def _lapsed(owner: str, moment: datetime) -> ColumnElement[bool]:
    return (HandOut.owner == owner) & HandOut.session_id.is_(None) & (HandOut.lease_until < moment - KEEP_LAPSED)


def _taken(owner: str, moment: datetime) -> ColumnElement[bool]:
    return (HandOut.owner == owner) & HandOut.session_id.is_not(None) & (HandOut.taken_at < moment - KEEP_TAKEN)


async def owed(session: AsyncSession, owner: str, now: datetime | None = None) -> bool:
    """Whether `expire` has a claim to remove (a read)."""
    moment = _now(now)
    return await session.scalar(select(HandOut.id).where(_lapsed(owner, moment) | _taken(owner, moment)).limit(1)
                                ) is not None


async def expire(session: AsyncSession, owner: str, now: datetime | None = None) -> int:
    """Remove the claims nobody took (an hour after they lapsed) and the ones taken (a day after). A lapsed claim
    already holds nothing back: `held` reads the lease. Returns how many rows went. Only the claims nobody took are
    lapses (the silent figure `claims_lapsed`): a taken claim is tidied as a matter of course, counting for nothing."""
    moment = _now(now)
    with queue.exempt("a lapsed claim already holds nothing back (`held` reads the lease): the rows are only tidied"):
        lapsed = await session.execute(delete(HandOut).where(_lapsed(owner, moment)))
        tidied = await session.execute(delete(HandOut).where(_taken(owner, moment)))
    from app.jobsearch.figures import silent  # late: the figures read the work's modules

    nobody_took = int(lapsed.rowcount or 0)  # pyright: ignore[reportAttributeAccessIssue]
    silent.note("claims_lapsed", nobody_took)
    return nobody_took + int(tidied.rowcount or 0)  # pyright: ignore[reportAttributeAccessIssue]


# --- the lease of a batch on the row it was handed from ---------------------------------------------------------------

#: How long a batch is a session's once handed out: another session is not handed those items until it is answered or
#: this many seconds pass. A session answers a batch within minutes; a lapsed lease hands the batch to another.
ITEM_LEASE_SECONDS = 600
LEASES = "leases"
SESSIONS = "sessions"


def leased(holder, key: str, now: datetime | None = None) -> set[str]:
    """The ids (`key`: the ledger the holder keeps them under, "handed" for the tagging job) whose lease on `holder`
    (a tagging job: anything with `counts`) has not lapsed."""
    live = ((holder.counts or {}).get(LEASES) or {}).get(key) or {}
    return {i for i, until in live.items() if datetime.fromisoformat(until) > _now(now)}


def lease(holder, key: str, ids, now: datetime | None = None) -> None:
    """Lease these ids to the session just handed them, and drop the lapsed leases. The caller holds the row's lock
    (`lock_holder`) and the route commits."""
    moment = _now(now)
    until = (moment + timedelta(seconds=ITEM_LEASE_SECONDS)).isoformat()
    every = dict((holder.counts or {}).get(LEASES) or {})
    live = {i: u for i, u in (every.get(key) or {}).items() if datetime.fromisoformat(u) > moment}
    live.update({i: until for i in ids})
    holder.counts = {**(holder.counts or {}), LEASES: {**every, key: live}}


def session_took(holder, key: str, sid: str | None) -> tuple[int, int]:
    """(items, characters) the session `sid` has been handed from `holder` under `key`: what a session's batch is
    counted by. (0, 0) for a call that names no session."""
    if not sid:
        return 0, 0
    took = (((holder.counts or {}).get(SESSIONS) or {}).get(key) or {}).get(sid[:80]) or [0, 0]
    return int(took[0]), int(took[1])


def note_session(holder, key: str, sid: str | None, items: int, chars: int) -> None:
    """Add what the session `sid` was just handed to its count (`session_took`). The caller holds the row's lock."""
    if not sid or not items:
        return
    n, c = session_took(holder, key, sid)
    every = dict((holder.counts or {}).get(SESSIONS) or {})
    every[key] = {**(every.get(key) or {}), sid[:80]: [n + items, c + chars]}
    holder.counts = {**(holder.counts or {}), SESSIONS: every}


async def lock_holder(session: AsyncSession, holder) -> None:
    """Read the row again, so two sessions asking at once are handed their batches one after the other (the write
    transaction is the one writer) and the second sees the first's leases."""
    await session.refresh(holder)
