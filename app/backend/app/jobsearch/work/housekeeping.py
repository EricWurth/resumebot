"""The app's own housekeeping (docs/PRD.md path 47.5): what a runner's ask for work used to do on the way, so that the
ask only reads what is waiting. Resuming an orphaned search, failing the jobs that took too long
(`role_parse.expire`, `role_check.expire`, the Find Gaps sweeps, the browser's leases), the catch-up's next role, the
one-off tagging that has no role left, starting the next queued job of the pool, and removing the hand-out claims that
lapsed (`hand_outs.py`). One pass (`settle`) does all of it, in the order the ask did; the work queue's ticks run
its parts (`work/queue/handlers.py`).

The work queue's dispatcher runs the parts: the minute tick runs
`MINUTE` (the orphaned search, the jobs that took too long, the tagging job, the catch-up) and `LEASES` (the items
whose lease ran out go back), the hour tick runs `HOUR` (the rows of ended jobs and the retries of the master's
jobs, the lapsed claims, the tab register), and the pool's pull runs from `pool.owed`. `settle` with no `parts`
runs all of `ORDER`, the whole old pass in the order the ask did it, for the tests that need every part.

It is the only settler: no read settles on the way (the kinds' `free` and `waiting`, the walk, the ask), so what a read
answers is what the last pass left, and a caller that needs the pass first runs `settle`.

Apart from the pass, the hour tick clears the stored copies of postings that a newer copy replaced over seven days ago
(`clear_old_copies`, docs/PRD.md 47.9), so that they do not build up."""

import asyncio
import json
import logging
import time
import uuid
import zlib
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import ColumnElement, Select, and_, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, load_only

from app import db, jsonsql
from app.jobsearch import off_turn
from app.jobsearch.models import CleansedPosting, JobPosting, Opportunity, RawPosting, RoleRank

log = logging.getLogger(__name__)

#: The parts of a pass, in the order the ask did them.
ORDER = ("search_steps", "jobs", "browser", "tagging", "catch_up", "queued", "claims")
#: What the minute tick runs: an open search whose session went silent, the jobs no session took or finished in time
#: (the failing half of `jobs`), the tagging job with no role left, the catch-up's next role.
MINUTE = ("search_steps", "jobs_late", "tagging", "catch_up")
#: What the hour tick runs: the other half of `jobs` (the rows of ended jobs, and the master's jobs made again when they
#: were lost or failed), and the lapsed hand-out claims.
HOUR = ("jobs_old", "claims")
#: What the minute tick also runs: the items whose lease ran out go back to the queue. The whole pass does it in its
#: `browser` part. Nothing in the pass makes the queue: `browser.reconcile` does.
LEASES = ("leases",)

#: When the last pass finished in this program; None until the first pass after a start. The minute tick writes it,
#: and the dispatcher's (`dispatcher.last_pass`), to the engine's facts (`handlers.stamp_passes`), and the action
#: door's `health` reads them there (PRD path 50.5).
last_pass: datetime | None = None


def _checks(owner: str) -> dict[str, Callable[[AsyncSession], Awaitable[bool]]]:
    """The look of each part that runs every minute or hour and mostly finds nothing to do, by name: whether the part
    would write, asked on a reader. Each is exactly the condition under which its part writes, so a part never skips
    what it would have done; a part with no look here always begins."""
    from app.agents import roster
    from app.jobsearch.browser import leases as browser_leases
    from app.jobsearch.gaps import coach as gap_coach
    from app.jobsearch.gaps import drafts as gap_drafts
    from app.jobsearch.gaps import runs as find_gaps
    from app.jobsearch.jobs import check as role_check
    from app.jobsearch.jobs import parse as role_parse
    from app.jobsearch.missions import catch_up
    from app.jobsearch.missions import search_run as run
    from app.jobsearch.resume import cleansed_master, structured_profile
    from app.jobsearch.work import hand_outs, tagging

    async def search_owed(looking: AsyncSession) -> bool:
        open_run = await run.open_run(looking, owner)
        return open_run is not None and roster.is_stale(open_run, (await roster.clocks(looking, owner)).stuck)

    async def late_owed(looking: AsyncSession) -> bool:
        return (await role_parse.owed_late(looking, owner) or await role_check.owed_late(looking, owner)
                or await find_gaps.owed_late(looking, owner) or await gap_drafts.owed_late(looking, owner)
                or await gap_coach.owed_late(looking, owner))

    async def old_owed(looking: AsyncSession) -> bool:
        return (await role_parse.owed_old(looking, owner) or await role_check.owed_old(looking, owner)
                or await find_gaps.owed_old(looking, owner) or await gap_drafts.owed_old(looking, owner)
                or await gap_coach.owed_old(looking, owner)
                or await cleansed_master.needed(looking, owner) is not None
                or await structured_profile.needed(looking, owner) is not None)

    return {
        "search_steps": search_owed,
        "jobs_late": late_owed,
        "jobs_old": old_owed,
        "leases": lambda looking: browser_leases.owed(looking, owner, datetime.now(UTC)),
        "tagging": lambda looking: tagging.owed(looking, owner),
        "catch_up": lambda looking: _any(catch_up.running(looking, owner)),
        "claims": lambda looking: hand_outs.owed(looking, owner),
    }


async def _any(running) -> bool:
    return bool(await running)


async def settle(session: AsyncSession, owner: str, parts: tuple[str, ...] | None = None) -> dict[str, int]:
    """One pass of housekeeping. Each part is in a savepoint and its failure is logged, so one bad part never keeps the
    rest from running, and each part ends its own transaction (`db.release_if_free`): the rows one part writes are not
    held through the reads of the parts after it (inside a savepoint of the caller's, nothing is ended, and the pass is
    the one transaction it was). The caller commits what is left open. Returns what it did, by part, for the log and
    the tests.

    `parts` names the ones to run (the queue's ticks ask for `MINUTE`, `HOUR` or `LEASES`); by default the whole pass
    (`ORDER`)."""
    from app.agents import roster
    from app.jobsearch.browser import leases as browser_leases  # they read this module
    from app.jobsearch.figures import silent  # the day's count of what a part fixed without saying so
    from app.jobsearch.gaps import coach as gap_coach  # they read this module
    from app.jobsearch.gaps import drafts as gap_drafts  # they read this module
    from app.jobsearch.gaps import runs as find_gaps  # they read this module
    from app.jobsearch.jobs import check as role_check  # they read this module
    from app.jobsearch.jobs import parse as role_parse  # they read this module
    from app.jobsearch.missions import catch_up  # they read this module
    from app.jobsearch.missions import search_run as run  # they read this module
    from app.jobsearch.resume import cleansed_master, structured_profile  # they read this module
    from app.jobsearch.work import hand_outs, session_kinds, tagging  # they read this module

    did: dict[str, int] = {}

    async def owed_by(check) -> bool:
        """Whether a part has anything to write, asked on a reader (`off_turn.reading`: a writer's session takes the
        file's one turn at its first statement, a read too). A look that fails counts as owed: the part then runs."""
        try:
            async with off_turn.reading(session) as looking:
                return bool(await check(looking))
        except Exception:
            log.warning("housekeeping: the look at what is owed failed; the part runs", exc_info=True)
            return True

    async def part(name: str, step) -> None:
        """One part in a savepoint. A part with an `owed` look (`checks`) that finds nothing owed does not begin."""
        try:
            if name in checks and not await owed_by(checks[name]):
                did[name] = 0  # looked at, with nothing owed
                await db.release_if_free(session)
                return
            async with session.begin_nested():
                did[name] = int(await step() or 0)
        except Exception:
            log.warning("housekeeping: %s failed", name, exc_info=True)
        await db.release_if_free(session)

    async def search_steps() -> int:
        open_run = await run.open_run(session, owner)
        if open_run is None:
            return 0
        stuck_after = (await roster.clocks(session, owner)).stuck
        if roster.resume_if_stale(open_run, stuck_after):  # an orphaned search is the one about to be worked on again
            silent.note("searches_resumed")
        return 1

    async def expire_jobs() -> int:
        await role_parse.expire(session, owner)
        await cleansed_master.ensure(session, owner)   # the master's claims job, for a Sonnet session
        await structured_profile.ensure(session, owner)  # the master's own job, remade if it was lost or failed
        await role_check.expire(session, owner)
        await find_gaps.expire(session, owner)
        await gap_drafts.expire(session, owner)
        await gap_coach.expire(session, owner)
        return 1

    async def fail_late_jobs() -> int:
        """The failing half of `expire_jobs`, for the minute tick: the jobs no session took or finished in time."""
        await role_parse.expire(session, owner, drop_old=False)
        await role_check.expire(session, owner, drop_old=False)
        await find_gaps.expire(session, owner, drop_old=False)
        await gap_drafts.expire(session, owner, drop_old=False)
        await gap_coach.expire(session, owner, drop_old=False)
        return 1

    async def drop_old_jobs() -> int:
        """The rest of `expire_jobs`, for the hour tick: the rows of ended jobs, and the master's jobs made again."""
        await role_parse.expire(session, owner, fail_late=False)
        await cleansed_master.ensure(session, owner)
        await structured_profile.ensure(session, owner)
        await role_check.expire(session, owner, fail_late=False)
        await find_gaps.expire(session, owner, fail_late=False)
        await gap_drafts.expire(session, owner, fail_late=False)
        await gap_coach.expire(session, owner, fail_late=False)
        return 1

    async def browser() -> int:
        silent.note("leases_expired", await browser_leases.expire(session, owner, datetime.now(UTC)))
        return 1

    async def leases() -> int:
        """The same expiry with its own count, for the minute tick: the items whose lease ran out go back."""
        expired = await browser_leases.expire(session, owner, datetime.now(UTC))
        silent.note("leases_expired", expired)
        return expired

    async def tagging_job() -> int:
        return int(await tagging.settle(session, owner) is not None)

    async def catch_up_next() -> int:
        await catch_up.hand_on(session, owner)
        return 1

    checks = _checks(owner)
    steps = {
        "search_steps": search_steps,
        "jobs": expire_jobs,
        "jobs_late": fail_late_jobs,
        "jobs_old": drop_old_jobs,
        "browser": browser,
        "leases": leases,
        "tagging": tagging_job,
        "catch_up": catch_up_next,
        "queued": lambda: session_kinds.pull(session, owner),
        "claims": lambda: hand_outs.expire(session, owner),
    }
    for name in parts if parts is not None else ORDER:
        await part(name, steps[name])
    return did


# --- the stored copies of postings that a newer copy replaced -------------------------------------------------------

#: How long a stored copy of a posting is kept after a newer copy replaced it (docs/PRD.md 47.9).
KEEP_REPLACED = timedelta(days=7)
#: One search reads this many raw rows (by `seq`), one transaction clears the copies of this many, and one pass (an
#: hour tick) clears this many rows at most: the writer's turn is never held long, and what is left goes at the next.
CLEAR_SPAN = 5_000
CLEAR_BATCH = 200
CLEAR_CAP = 5_000


def _at(row: type[RawPosting], other: type[RawPosting]) -> tuple[ColumnElement[bool], ...]:
    """`other` is a raw row at `row`'s address: the rows of one posting (`raw_copies`)."""
    return other.owner == row.owner, other.source_id == row.source_id, other.ext_id == row.ext_id


def _current(copy: type[CleansedPosting], row: type[RawPosting], *of_row: ColumnElement[bool]) -> ColumnElement[bool]:
    """A posting names this cleansed copy of this raw row as its current one: the posting the row names or the one at
    the row's address, each found by a key. A posting names the copy of the newest raw row at its own address
    (`raw_copies.repoint`), so no other can; `_named_by_roles` asks about the rest all the same. `of_row` joins the
    copy to the row where the statement around it does not (each question is one flat subquery: one inside another
    would not be tied to the row of the statement)."""
    named = exists().where(*of_row, JobPosting.id == row.posting_id, JobPosting.current_cleansed_id == copy.id)
    there = exists().where(*of_row, JobPosting.owner == row.owner, JobPosting.employer_id == row.source_id,
                           JobPosting.ext_id == row.ext_id, JobPosting.current_cleansed_id == copy.id)
    return or_(named, there)


def _kept_row() -> ColumnElement[bool]:
    """The keep set, for a raw row (docs/PRD.md 58): the row is the newest at its posting's address that has a whole
    copy, or one of the rows that copy was built from (`from_raw`: an item row and a detail row both). A newer row that
    is not whole replaces none of them: once a posting's own text column is gone the whole copy is the only whole text,
    so no newer read, however thin, may take its rows away. A newer row whose copy is whole does replace them: it holds
    the text now."""
    from app.jobsearch.postings import raw_copies  # it reads this package

    best, copy, newer, newer_copy = (aliased(RawPosting), aliased(CleansedPosting), aliased(RawPosting),
                                     aliased(CleansedPosting))
    each = func.json_each(copy.from_raw).table_valued("value")
    newest_whole = and_(*_at(RawPosting, best), copy.raw_id == best.id, raw_copies.whole_copy(copy),
                        ~exists().where(*_at(best, newer), newer.seq > best.seq, newer_copy.raw_id == newer.id,
                                        raw_copies.whole_copy(newer_copy)))
    listed = exists().where(func.replace(each.c.value, "-", "") == RawPosting.id).correlate(RawPosting, copy)
    return exists().where(newest_whole, or_(best.id == RawPosting.id, listed))


def _kept_copy() -> ColumnElement[bool]:
    """The keep set, for a cleansed copy (joined to its raw row): the copy is whole, its row has no newer row at the
    address whose copy is whole, and no whole copy of the same row has a higher cleaner version. It is the posting's
    newest whole copy, and nothing replaces it but a newer whole copy."""
    from app.jobsearch.postings import raw_copies  # it reads this package

    newer, newer_copy, upper = aliased(RawPosting), aliased(CleansedPosting), aliased(CleansedPosting)
    return and_(raw_copies.whole_copy(CleansedPosting),
                ~exists().where(*_at(RawPosting, newer), newer.seq > RawPosting.seq, newer_copy.raw_id == newer.id,
                                raw_copies.whole_copy(newer_copy)),
                ~exists().where(upper.raw_id == CleansedPosting.raw_id,
                                upper.cleaner_version > CleansedPosting.cleaner_version, raw_copies.whole_copy(upper)))


def _row_replaced(cutoff: datetime) -> tuple[ColumnElement[bool], ...]:
    """What makes a raw row (`RawPosting`) one to clear. All of: it names a posting; a newer row (a higher `seq`) of
    its kind from its reader is held for the same posting and was itself fetched before the cutoff; it is not a whole
    read of a board page (`raw_copies.board_page()`, which the board readers go back to); it was not fetched with
    the posting's newest detail row (the rows of one answer share their fetch time and are read together); no rank
    names a cleansed copy of it; no posting names one as its current copy; and it is not in the keep set (`_kept_row`:
    the newest row with a whole copy, and the rows that copy was built from).

    A detail row is replaced only by a newer row of its own link: an answer of several replies writes a row only for
    the reply that changed (`raw_copies._keep_sent`), so the others' rows stay the newest of their links, which a
    re-parse replays by link (`reparse.parsed`)."""
    from app.jobsearch.postings import raw_copies  # it reads this package

    newer, detail, copy = aliased(RawPosting), aliased(RawPosting), aliased(CleansedPosting)
    replaced = exists().where(
        *_at(RawPosting, newer), newer.posting_id == RawPosting.posting_id, newer.seq > RawPosting.seq,
        newer.kind == RawPosting.kind, newer.reader == RawPosting.reader, newer.fetched_at < cutoff,
        or_(RawPosting.kind != raw_copies.DETAIL, newer.url.is_not_distinct_from(RawPosting.url)))
    newest_detail = (select(detail.fetched_at).where(*_at(RawPosting, detail), detail.kind == raw_copies.DETAIL)
                     .order_by(detail.seq.desc()).limit(1).scalar_subquery())
    ranked = exists().where(copy.raw_id == RawPosting.id, RoleRank.cleansed_id == copy.id)
    current = _current(copy, RawPosting, copy.raw_id == RawPosting.id)
    return (RawPosting.posting_id.is_not(None), RawPosting.reader != raw_copies.board_page(), replaced,
            RawPosting.fetched_at.is_distinct_from(newest_detail), ~ranked, ~current, ~_kept_row())


def _copy_replaced(cutoff: datetime) -> tuple[ColumnElement[bool], ...]:
    """What makes a cleansed copy (`CleansedPosting`, joined to its raw row) one to clear though its raw row stays.
    All of: its raw row names a posting; either the row is not the newest at the posting's address and a newer copy of
    the same posting (one of a later raw row, or of the same row by a later cleaner) was itself cleaned before the
    cutoff, or a newer cleaner's copy of this very row was (the newest row included); no
    rank names it; no posting names it as its current copy; and it is not the posting's newest whole copy
    (`_kept_copy`). Nothing reads such a copy: a posting's copy is read
    through its pointer, and a raw row is asked for its copy only when it is the posting's newest
    (`raw_copies.current_copies`, `recleanse`, `repoint`)."""
    later, of, newer = aliased(RawPosting), aliased(RawPosting), aliased(CleansedPosting)
    upgrade = aliased(CleansedPosting)
    not_newest = exists().where(*_at(RawPosting, later), later.seq > RawPosting.seq)
    replaced = exists().where(
        newer.raw_id == of.id, *_at(RawPosting, of), of.posting_id == RawPosting.posting_id,
        or_(of.seq > RawPosting.seq, newer.cleaner_version > CleansedPosting.cleaner_version),
        of.seq >= RawPosting.seq, newer.cleaned_at < cutoff)
    ranked = exists().where(RoleRank.cleansed_id == CleansedPosting.id)
    # An older cleaner's copy of a row that holds a newer cleaner's copy too (a re-cleaning of the same bytes), on the
    # posting's newest row as well: the readers take the highest version (`raw_copies._current_by_the_rows`) or the
    # current one (`raw_copies.current_copies`), so the older is read by none. It was the residue the pass left behind.
    upgraded = exists().where(upgrade.raw_id == CleansedPosting.raw_id,
                              upgrade.cleaner_version > CleansedPosting.cleaner_version, upgrade.cleaned_at < cutoff)
    return (RawPosting.posting_id.is_not(None), or_(and_(not_newest, replaced), upgraded), ~ranked,
            ~_current(CleansedPosting, RawPosting), ~_kept_copy())


def _rows_to_clear(cutoff: datetime) -> Select[int]:
    """The `seq` of each raw row to clear."""
    return select(RawPosting.seq).where(*_row_replaced(cutoff))


def _rows_with_copies_to_clear(cutoff: datetime) -> Select[int]:
    """The `seq` of each raw row that stays and holds a cleansed copy to clear."""
    return (select(RawPosting.seq).join(CleansedPosting, CleansedPosting.raw_id == RawPosting.id)
            .where(*_copy_replaced(cutoff)).distinct())


async def _found(statement: Select[int]) -> list[int]:
    """What a search finds, read in a reader's transaction of its own: it takes no turn, and it sees what the
    transactions before it cleared."""
    async with db.read_session_factory()() as reader:
        return list((await reader.scalars(statement)).all())


async def _named_by_roles(session: AsyncSession, copies: Sequence[uuid.UUID]) -> set[uuid.UUID]:
    """Of these cleansed copies, the ones a posting of any role names as its current copy, wherever that posting is:
    one read of the index that holds the roles' postings with their copies (`ix_js_postings_owner_role_copy`), not of
    the table, whose rows carry the postings' text. A role would show no copy if its posting's went."""
    if not copies:
        return set()
    named = await session.scalars(select(JobPosting.current_cleansed_id).where(
        JobPosting.opportunity_id.is_not(None), JobPosting.current_cleansed_id.is_not(None),
        db.among(JobPosting.current_cleansed_id, copies)))
    return {copy for copy in named.all() if copy is not None}


async def _clear_rows(seqs: Sequence[int], cutoff: datetime) -> tuple[int, int]:
    """Clear these raw rows, each looked at again in the transaction that deletes it (a posting's pointer has no
    foreign key, and the search read them in another transaction). The database deletes a row's cleansed copies with
    it. Returns (the rows, the cleansed copies) cleared."""
    async with db.session_factory()() as session:
        rows = (await session.scalars(select(RawPosting).options(load_only(RawPosting.seq, RawPosting.id)).where(
            RawPosting.seq.in_(seqs), *_row_replaced(cutoff)))).all()
        copies = (await session.execute(select(CleansedPosting.id, CleansedPosting.raw_id).where(
            CleansedPosting.raw_id.in_([row.id for row in rows])))).all()
        named = await _named_by_roles(session, [copy.id for copy in copies])
        kept = {copy.raw_id for copy in copies if copy.id in named}
        gone = [row for row in rows if row.id not in kept]
        for row in gone:
            await session.delete(row)
        await session.commit()
    return len(gone), sum(1 for copy in copies if copy.raw_id not in kept)


async def _clear_copies(seqs: Sequence[int], cutoff: datetime, room: int) -> int:
    """Clear the replaced cleansed copies of these raw rows, `room` of them at most, each looked at again in the
    transaction that deletes it. Returns how many were cleared."""
    async with db.session_factory()() as session:
        copies = (await session.scalars(
            select(CleansedPosting).options(load_only(CleansedPosting.id))
            .join(RawPosting, RawPosting.id == CleansedPosting.raw_id)
            .where(RawPosting.seq.in_(seqs), *_copy_replaced(cutoff)).order_by(RawPosting.seq))).all()
        named = await _named_by_roles(session, [copy.id for copy in copies])
        gone = [copy for copy in copies if copy.id not in named][:room]
        for copy in gone:
            await session.delete(copy)
        await session.commit()
    return len(gone)


async def heal_role_texts() -> int:
    """Heal the roles whose text pointer is broken (`text.broken_pointers`: a role that names a posting for its text
    whose current copy is gone or not whole), `CLEAR_BATCH` roles at a time, before the clear below can take what is
    left: the posting is pointed at its newest whole copy again, or the text it holds is written into the role while it
    can still be had (`text.heal_pointers`). The roles are found on a reader, and each batch is one short transaction of
    its own. A role whose text is gone altogether is logged and left. Returns how many roles were healed."""
    from app.jobsearch.postings import text  # it reads this package

    async with db.read_session_factory()() as reader:
        found = (await reader.execute(select(Opportunity.owner, Opportunity.id).where(
            Opportunity.text_posting_id.is_not(None), *text.broken_pointers_where())
            .order_by(Opportunity.owner, Opportunity.id).limit(CLEAR_BATCH))).all()
    by_owner: dict[str, list[uuid.UUID]] = {}
    for owner, role_id in found:
        by_owner.setdefault(owner, []).append(role_id)
    healed = 0
    for owner, ids in by_owner.items():
        async with db.session_factory()() as session:
            done = await text.heal_pointers(session, owner, ids)
            await session.commit()
        healed += done.repointed + done.written
    return healed


#: The day (by the tick's clock) the statistics were last refreshed in this program; the first hour tick of a day
#: refreshes them (`refresh_statistics`).
_statistics_day = None


async def refresh_statistics(now: datetime) -> int:
    """Once a day, the first hour tick: refresh the planner's statistics (`sqlite_stat1`), which `PRAGMA optimize`
    leaves at old row counts until a table has grown about tenfold (`db.ANALYSIS_LIMIT`). One table at a time,
    each index in a short turn of its own (`db.refresh_statistics`); a table that fails is logged and the rest go on.
    Returns how many tables were refreshed."""
    global _statistics_day
    if _statistics_day == now.date():
        return 0
    _statistics_day = now.date()
    done = 0
    try:
        for table in await db.statistics_tables():
            try:
                await db.refresh_statistics(table)
                done += 1
            except Exception:
                log.warning("housekeeping: refreshing the statistics of %s failed", table, exc_info=True)
    except Exception:
        log.warning("housekeeping: listing the tables for their statistics failed", exc_info=True)
    return done


#: The database and the day (by the tick's clock) of the last pass here that went over every raw row and cleared
#: nothing. Nothing a pass looks at moves except with the clock (a copy comes due as the days pass) or with a read, and
#: either leaves the rows a day late at worst, so the day's other ticks do not search again (the searches are about
#: 460 statements over the whole table, 15 to 20 seconds with nothing to clear). A pass that cleared something, or
#: failed, leaves it unset, so a backlog goes on at the next tick. The database is part of it so that a second one in
#: the same program (a test's) is never taken for the first. Held in this program only: a restart looks again.
_clean_pass: tuple[object, date] | None = None


async def clear_old_copies(now: datetime) -> tuple[int, int]:
    """Clear the stored copies of postings that a newer copy replaced more than `KEEP_REPLACED` ago (docs/PRD.md
    47.9): the raw rows `_row_replaced` describes, each with its cleansed copies, and the cleansed copies
    `_copy_replaced` describes. The newest copies of a posting, the copy it names and every copy a rank names stay,
    whatever their age, and no posting, role, stage move, rank or pointer is written.

    The raw rows are gone through in order, `CLEAR_SPAN` of them to a search, each search in a reader's transaction;
    what a search finds is cleared `CLEAR_BATCH` rows at a time, each batch in a short transaction of its own that
    looks at the rows again. A pass stops at `CLEAR_CAP` rows and the next begins again from the first row, so a
    backlog goes over several passes. A pass that went over every row and cleared nothing is not made again that day
    (`_clean_pass`). It deletes through the session, row by row: neither table is one the work queue
    watches. Returns (the raw rows, the cleansed copies) cleared, and logs them in one line when there were any."""
    global _clean_pass
    cutoff = now - KEEP_REPLACED
    try:
        await heal_role_texts()  # first: a role that names a text that is no longer whole is given it, while it can be
    except Exception:
        log.warning("housekeeping: healing the roles' text pointers failed", exc_info=True)
    if _clean_pass == (db.engine(), now.date()):
        await refresh_statistics(now)
        return 0, 0
    last = (await _found(select(func.coalesce(func.max(RawPosting.seq), 0))))[0]
    rows = with_rows = copies = 0
    try:
        for start in range(0, last, CLEAR_SPAN):
            window = (RawPosting.seq <= start + CLEAR_SPAN,)
            after = start
            while (room := CLEAR_CAP - rows - copies) > 0:
                seqs = await _found(_rows_to_clear(cutoff).where(RawPosting.seq > after, *window)
                                    .order_by(RawPosting.seq).limit(min(room, CLEAR_BATCH)))
                if not seqs:
                    break
                cleared = await _clear_rows(seqs, cutoff)
                rows, with_rows, after = rows + cleared[0], with_rows + cleared[1], seqs[-1]
            after = start
            while (room := CLEAR_CAP - rows - copies) > 0:
                seqs = await _found(_rows_with_copies_to_clear(cutoff).where(RawPosting.seq > after, *window)
                                    .order_by(RawPosting.seq).limit(min(room, CLEAR_BATCH)))
                if not seqs:
                    break
                copies, after = copies + await _clear_copies(seqs, cutoff, room), seqs[-1]
            if CLEAR_CAP - rows - copies <= 0:
                break
        else:
            _clean_pass = (db.engine(), now.date()) if not (rows or with_rows or copies) else None
    finally:
        await refresh_statistics(now)  # the hour tick's other file-wide upkeep; never raises
        if rows or with_rows or copies:
            log.info("housekeeping: cleared %d raw rows and %d cleansed copies of postings (stored copies a newer copy "
                     "replaced over %d days ago)", rows, with_rows + copies, KEEP_REPLACED.days)
    return rows, with_rows + copies


# --- the old page bodies and the repeated text (the database plan's W5c) ----------------------------------------------

#: What one batch of the clear aims to spend writing, and the batch sizes it keeps between: about a quarter of a second
#: of the writer's turn, then the turn is let go and the pass waits `CLEAR_PAUSE` for a writer that queued behind it.
BODY_BATCH_MS = 250
BODY_BATCH_FIRST, BODY_BATCH_LEAST, BODY_BATCH_MOST = 50, 10, 400
CLEAR_PAUSE = 0.05


def _owed() -> ColumnElement[bool]:
    """A raw row the clear still owes: it holds a body, or its `parsed` still repeats a text its `text` column does not
    hold. A finished row matches neither, so the data shows what is done and no progress is kept."""
    said = jsonsql.field(RawPosting.parsed, "text")
    return or_(func.length(RawPosting.body) > 0,
               and_(or_(RawPosting.text.is_(None), RawPosting.text == ""), said.is_not(None), said != ""))


async def old_bodies_owed() -> bool:
    """Whether any raw row still holds a body or a repeated text (a read, on a reader: no turn)."""
    return bool(await _found(select(RawPosting.seq).where(_owed()).limit(1)))


def _read_out(body: bytes) -> dict | None:
    """The JSON object a row's old bytes hold (zlib-deflated, or plain), or None when they are not one."""
    for raw in (lambda: zlib.decompress(body), lambda: body):
        try:
            said = json.loads(raw())
        except (ValueError, zlib.error):
            continue
        return said if isinstance(said, dict) else None
    return None


def _converted(row: RawPosting, page: str) -> tuple[bytes, dict, str | None, bool, bool] | None:
    """What a raw row becomes: (the body, `parsed`, `text`, whether its body was emptied, whether its text moved), or
    None when it keeps what it holds. The body is emptied only when everything the code reads from it is held
    elsewhere: the text is in the `text` column or said in `parsed` (even said as none), and for a read of a board's
    page (`raw_copies.board_page`, whose read-out `raw_copies.page_read_out` takes from `parsed["read"]` when the bytes
    are gone) the read-out is first put in `parsed["read"]`, each key but the row's own text. A row that lacks the
    text, or whose page read-out cannot be read, keeps its body, for a reader to decide (a text that is in `parsed`
    still moves to its column: the row is never left without it)."""
    parsed = dict(row.parsed) if isinstance(row.parsed, dict) else {}
    text, moved = (row.text or None), False
    if text is None and isinstance(parsed.get("text"), str) and parsed["text"]:
        text, moved = parsed.pop("text"), True
    emptied = len(row.body) > 0
    if emptied and text is None and "text" not in parsed:
        emptied = False  # the text is said nowhere: the body may be the only place it is
    if emptied and page and row.reader == page:
        said = _read_out(row.body)
        if said is None:
            emptied = False  # a reader of the page's read-out could not take it from `parsed`
        else:
            parsed["read"] = {**{k: v for k, v in said.items() if not (k == "text" and v == text)},
                              **(parsed["read"] if isinstance(parsed.get("read"), dict) else {})}
    if not emptied and not moved:
        return None
    return (b"" if emptied else row.body), parsed, text, emptied, moved


async def _empty_bodies(seqs: Sequence[int], page: str) -> tuple[int, int]:
    """Write one batch: the rows are read again in the writer's turn (another transaction may have moved them), each
    becomes what `_converted` says, in one statement of its own that sets the text column, `parsed` and the empty body
    together, and the turn is committed and let go. Returns (the bodies emptied, the texts moved)."""
    emptied = moved = 0
    async with db.session_factory()() as session:
        rows = (await session.scalars(select(RawPosting).where(RawPosting.seq.in_(seqs), _owed()))).all()
        for row in rows:
            made = _converted(row, page)
            if made is None:
                continue
            row.body, row.parsed, row.text = made[0], made[1], made[2]
            emptied, moved = emptied + made[3], moved + made[4]
        await session.commit()
    return emptied, moved


async def clear_old_bodies(stopped: Callable[[], bool] = lambda: False, *,
                           target_ms: int = BODY_BATCH_MS) -> tuple[int, int] | None:
    """The clear of the old page bodies and repeated text (the database plan's W5c): a resumable pass in batches of
    about `target_ms` of writing, from the lowest `seq` up. Each batch finds its rows on a reader, takes the writer's
    turn,
    looks at them again, writes, commits and lets the turn go, then waits `CLEAR_PAUSE`, so the page and the night's
    hand-ins are never held. No progress is kept: the rows still owed (`_owed`) are the work, so a stop, a crash or a
    restart loses nothing and a second run clears nothing. A row that keeps its body (`_converted`) is passed over, not
    asked again in the run. Checks `stopped` before each batch. Returns (the bodies emptied, the texts moved) when it
    went through every row, None when `stopped` ended it."""
    from app.jobsearch.postings import raw_copies  # it reads this package

    page = raw_copies.board_page()
    size, after, emptied, moved = BODY_BATCH_FIRST, 0, 0, 0
    while not stopped():
        seqs = await _found(select(RawPosting.seq).where(_owed(), RawPosting.seq > after)
                            .order_by(RawPosting.seq).limit(size))
        if not seqs:
            return emptied, moved
        began = time.monotonic()
        cleared = await _empty_bodies(seqs, page)
        spent = max(time.monotonic() - began, 0.001) * 1000
        emptied, moved, after = emptied + cleared[0], moved + cleared[1], seqs[-1]
        size = max(BODY_BATCH_LEAST, min(BODY_BATCH_MOST, int(size * min(2.0, target_ms / spent)) or 1))
        await asyncio.sleep(CLEAR_PAUSE)
    return None
