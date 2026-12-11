"""Where the night's board read has got to, kept on its mission run (`MissionRun.started`) so that a read the app's
restart cut short carries on with the sites and the job texts it had not reached (the restart's `recover`,
`ReadBoards.recover`, reached through `missions.settle_after_restart`)
and the mission page can say how far it is (`label`).

The read's own task sets `READ_RUN` to its run; anywhere else (a test, a request) no run is set and every call here
does nothing. Each note is written in a session of its own, so it never waits on the read's step: the caller hands its
session over and a note first ends that session's transaction (`db.release_if_free`: the writer's turn is one for a
file, so a second writer opened while the step's transaction holds it would wait for the step, which waits for it), so
what is noted as done is done on disk. What the run holds is read in a reader's session, which takes no turn."""

import logging
import uuid
from collections.abc import Callable
from contextvars import ContextVar
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.errors import Busy
from app.jobsearch.missions import busy
from app.jobsearch.models import MissionRun

log = logging.getLogger(__name__)


def _tally(how: str, name: str, amount: float) -> None:
    """Put a figure in the day's tally (`work/day_tally.py`; what the night left, `missions/night_left.py`). The sites
    owed (`owed:boards`, when a part knows its count) and done (`done:boards`, with each batch noted) and the texts owed
    and done (`owed:texts`, `done:texts`) are kept there, so a failed read still says what it owed. Never raises."""
    try:
        from app.jobsearch.work import day_tally, hours  # late: `hours` reads the profile, which reads missions

        getattr(day_tally, how)(hours.day_of(), name, amount)
    except Exception:  # a tally that fails says nothing
        log.debug("day tally note failed", exc_info=True)

#: The counts a read's parts note on the run, added together (`note_counts`): `employers` is the sites a part had to
#: read in all, the same for a part taken up again, so it is the largest noted, never a sum.
_KEPT = ("employers", "failed", "seen", "new", "closed", "reopened", "unread", "cut", "rested")
_FAULTS_KEPT = 20

READ_RUN: ContextVar[uuid.UUID | None] = ContextVar("read_run", default=None)

#: The part of the night's read that is going (its key, `name|stretch|try`, and the dict it fills as it goes: the
#: `into` of `postings.refresh`), set by the read's `_part`. Each batch of sites noted as read (`note_sites`) notes
#: the part's counts so far in the same write, so a part that is cut off or cancelled keeps what it counted (the week
#: of nights to 2026-11-28: a read that was killed lost every count it had).
PART: ContextVar[tuple[str, dict] | None] = ContextVar("read_part", default=None)


async def _started() -> dict:
    run_id = READ_RUN.get()
    if run_id is None:
        return {}
    async with db.read_session_factory()() as session:
        entry = await session.get(MissionRun, run_id)
    return dict(entry.started or {}) if entry is not None else {}


async def _change(session: AsyncSession, change: Callable[[dict], None]) -> None:
    run_id = READ_RUN.get()
    if run_id is None:
        return
    await db.release_if_free(session)  # the step's own transaction holds the turn this note's session asks for

    async def write() -> None:
        async with db.session_factory()() as noting:
            entry = await noting.get(MissionRun, run_id)
            if entry is None:
                return
            started = dict(entry.started or {})
            change(started)
            entry.started = started
            await noting.commit()

    await busy.retrying("the read's progress note", write)  # a busy database is waited out (PRD 28.17)


_PROGRESS = ("sites_done", "read_parts", "details_done", "details_total", "read_counts", "read_counts_base",
             "read_snaps", "spent_before")


async def reset(session: AsyncSession) -> None:
    """A read that begins afresh has done nothing yet, unless it goes on with what the day's earlier read left (the
    owner, 2026-11-28: a read cut at a block's end goes on in the day's next block). That one is named on its run
    (`carry_from`, set by `missions.kinds.read_boards`): its sites, its job texts and its counts are this read's
    starting point, so the day's boards are read once and the day's number of descriptions is one number."""
    earlier: dict = {}
    if (carry := (await _started()).get("carry_from")) is not None:
        async with db.read_session_factory()() as reader:
            before = await reader.get(MissionRun, uuid.UUID(str(carry)))
        earlier = dict(before.started or {}) if before is not None else {}

    def clear(started: dict) -> None:
        for key in _PROGRESS:
            started.pop(key, None)
        if not earlier:
            return
        for key in ("sites_done", "read_parts", "details_done", "details_total"):
            if earlier.get(key) is not None:
                started[key] = earlier[key]
        # what the earlier read counted is this read's base: its own counts add to it (`_total`)
        started["read_counts_base"] = {k: v for k, v in (earlier.get("read_counts") or {}).items() if k in _KEPT
                                       or k in ("rests", "faults")}
        # the pages it read to learn where postings are came out of the day's number too (`details_before`)
        started["spent_before"] = int(earlier.get("spent_before") or 0) + int(earlier.get("places_read") or 0)
        _total(started)
    await _change(session, clear)


async def carried() -> bool:
    """Whether this read goes on with the day's earlier one (`reset`): what the day's number allows, the careers pages
    and the board feed's searches were done by that one, and are not done again by the day's next block."""
    return (await _started()).get("carry_from") is not None


async def sites_done() -> set[str]:
    """The ids of the sites this run has finished reading (empty when there is no run)."""
    return set((await _started()).get("sites_done") or [])


#: The part name of the board feed's search (`actions.read_board_feed`): its counts are kept on the run like any
#: part's, search by search (`note_part`), and `read_counts` says it did (`BOARD_FEED_NOTED`).
BOARD_FEED = "the board feed"
BOARD_FEED_NOTED = "board_feed_noted"


async def note_part(session: AsyncSession) -> None:
    """Note what the part going has counted so far (its `into`, as `note_sites` does with each batch of sites), for a
    part that is read in units that are no sites (the board feed's searches): called as each unit is saved, so a read
    that is killed keeps the units before it. Nothing with no part or no run; bookkeeping, so a busy database only
    costs the note."""
    part = PART.get()
    if part is None:
        return
    try:
        await _change(session, lambda started: _store(started, part[0], snapshot_of(part[1])))
    except Busy:
        log.warning("the database stayed busy, so a part's counts were not noted on the run yet; the read goes on")


async def note_sites(session: AsyncSession, ids: list[uuid.UUID]) -> None:
    """Note the sites as read, and let `ids` go once they are noted. A note is bookkeeping: a database that stays busy
    past the retries leaves the ids in `ids` (the next note carries them) and the read goes on, so a busy moment never
    fails the part that is reading; the worst case is one site read again after a restart."""
    def add(started: dict) -> None:
        started["sites_done"] = [*dict.fromkeys([*(started.get("sites_done") or []), *map(str, ids)])]
        if (part := PART.get()) is not None:
            _store(started, part[0], snapshot_of(part[1]))
    if not ids:
        return
    try:
        await _change(session, add)
    except Busy:
        log.warning("the database stayed busy, so %d sites were not noted as read yet; the read goes on", len(ids))
        return
    _tally("add", "done:boards", len(ids))
    ids.clear()


def snapshot_of(into: dict) -> dict:
    """What a part has counted so far, from the dict it fills (`postings.refresh`'s `into`): the counts, the soft-limit
    rests and the faults told in the order of the employers."""
    counts = into.get("counts") or {}
    return {**{k: int(counts.get(k) or 0) for k in _KEPT}, "rests": list(into.get("rests") or []),
            "faults": [told for _, told in sorted(into.get("faults") or [], key=lambda f: f[0])][:_FAULTS_KEPT]}


def _total(started: dict) -> None:
    """The run's whole night's counts (`read_counts`): what was noted outright (`read_counts_base`) and every part's
    latest snapshot, one for each go at a part. `employers` is the sites a part had to read
    in all, the same for a part taken up again: the most one part noted, added across parts, never summed over
    stretches."""
    base = started.get("read_counts_base") or {}
    kept: dict[str, Any] = {k: int(base.get(k) or 0) for k in _KEPT}
    rests, faults = list(base.get("rests", [])), list(base.get("faults", []))
    sites: dict[str, int] = {}
    for key, snap in (started.get("read_snaps") or {}).items():
        part = key.split("|")[0]
        for k in _KEPT:
            if k == "employers":
                sites[part] = max(sites.get(part, 0), int(snap.get(k) or 0))
            else:
                kept[k] += int(snap.get(k) or 0)
        rests += snap.get("rests", [])
        faults += snap.get("faults", [])
    kept["employers"] = max(kept["employers"], sum(sites.values()))
    kept["rests"] = list(dict.fromkeys(rests))
    kept["faults"] = faults[:_FAULTS_KEPT]
    kept[BOARD_FEED_NOTED] = any(key.split("|")[0] == BOARD_FEED for key in (started.get("read_snaps") or {}))
    started["read_counts"] = kept


def _store(started: dict, part: str, snap: dict) -> None:
    """A part's counts so far, kept under its key (`name|stretch|try`: the part, the one go at it, the try), so a later
    note of the same go replaces the earlier and never adds to it, while a read taken up again (its own go) adds."""
    started["read_snaps"] = {**(started.get("read_snaps") or {}), part: snap}
    _total(started)


async def note_counts(session: AsyncSession, read: dict, part: str | None = None) -> None:
    """Add what a part of the read counted to the run's own (`read_counts`), so a read taken up again after a restart
    tells the whole night, not only its own stretch. Given `part` (`name|stretch|try`) the counts are that part's latest
    and replace what the part noted before; without, they are added. Best effort, like the site notes."""
    def add(started: dict) -> None:
        if part is not None:
            _store(started, part, {**{k: int(read.get(k) or 0) for k in _KEPT}, "rests": list(read.get("rests", [])),
                                   "faults": list(read.get("faults", []))[:_FAULTS_KEPT]})
            return
        kept = dict(started.get("read_counts_base") or {})
        for key in _KEPT:
            kept[key] = max(kept.get(key, 0), read.get(key, 0)) if key == "employers" else (
                kept.get(key, 0) + int(read.get(key) or 0))
        kept["rests"] = list(dict.fromkeys([*kept.get("rests", []), *read.get("rests", [])]))
        kept["faults"] = [*kept.get("faults", []), *read.get("faults", [])][:_FAULTS_KEPT]
        started["read_counts_base"] = kept
        _total(started)
    try:
        await _change(session, add)
    except Busy:
        log.warning("the database stayed busy, so a part's counts were not noted on the run")


async def counts_noted() -> dict | None:
    """The whole night's counts the run holds (None with no run, or before any part noted its own)."""
    return (await _started()).get("read_counts") or None


async def note_pause_end(session: AsyncSession, end: datetime) -> None:
    """A board was left unread because its host is paused by a first refusal that ends at `end`: the run keeps the
    earliest such end, and the schedule starts the read again then (`ReadBoards.starts_again`), in the block the pause
    ends in and not a day later (the owner, 2026-11-28: "Next block after 24 hours have passed")."""
    def put(started: dict) -> None:
        kept = started.get("pause_ends")
        started["pause_ends"] = min(end.isoformat(), kept) if isinstance(kept, str) else end.isoformat()
    await _change(session, put)


async def set_part(session: AsyncSession, name: str, count: int) -> None:
    """How many sites one of the read's two passes has to read (the built-in readers, the recipes)."""
    def put(started: dict) -> None:
        started["read_parts"] = {**(started.get("read_parts") or {}), name: count}
        _tally("top", "owed:boards", sum(started["read_parts"].values()))  # the sites the read owes, when a part knows
    await _change(session, put)


async def details_before() -> int:
    """The job texts this run has already fetched, before this stretch of it, and (for a read that goes on with the
    day's earlier one) the pages of the day that came out of the day's number before it."""
    started = await _started()
    return int(started.get("details_done") or 0) + int(started.get("spent_before") or 0)


async def set_details_total(session: AsyncSession, count: int) -> None:
    """The texts the read has to fetch, noted as the texts already done plus the `count` owed now, never less than the
    total already noted: the worker beside the boards notes what is owed at the block's start, the step after the boards
    what is left, and the line reads "job texts 100 of 300" with both counted (a resumed read has fewer waiting, and its
    total stands)."""
    def put(started: dict) -> None:
        started["details_total"] = max(int(started.get("details_total") or 0),
                                       int(started.get("details_done") or 0) + count)
    if READ_RUN.get() is not None:
        _tally("top", "owed:texts", count)  # the texts waiting when the step began, the day's largest
        started = await _started()
        if int(started.get("details_total") or 0) >= int(started.get("details_done") or 0) + count and (
                started.get("details_total")):
            await db.release_if_free(session)  # nothing to write for it, no turn to take
            return
    await _change(session, put)


async def note_details(session: AsyncSession, count: int) -> None:
    def add(started: dict) -> None:
        started["details_done"] = int(started.get("details_done") or 0) + count
        # texts that arrived during the night (read beside the boards) were not owed at the start: the total keeps up
        started["details_total"] = max(int(started.get("details_total") or 0), started["details_done"])
    if count:
        await _change(session, add)
        _tally("add", "done:texts", count)


def label(started: dict) -> dict | None:
    """The run's progress for the page, while it reads: `done` and `target` are its sites (the page shows them), and
    `text` says it all: "Sites 20 of 40 · job texts 100 of 300". None before the first site count is known."""
    total = sum((started.get("read_parts") or {}).values())
    if not started.get("reading") or total <= 0:
        return None
    done = min(len(started.get("sites_done") or []), total)
    text = f"Sites {done:,} of {total:,}"
    if int(started.get("details_total") or 0) > 0:
        text += f" · job texts {int(started.get('details_done') or 0):,} of {int(started['details_total']):,}"
    return {"done": done, "target": total, "text": text}
