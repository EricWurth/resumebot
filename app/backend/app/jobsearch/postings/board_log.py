"""The night log's lines for reading boards and texts: `board.read`, `read.groups`, `texts.end` (and the visit and sift
lines, which use `emit`/`num` here). Written after a board is saved, from values the read already holds: nothing here
takes a write turn, touches the database or raises (a failing line is dropped, never the board's save).

Employer names appear only on a WARNING line (a failed or refused board); an INFO line names the board by `employer8`
(the first eight characters of its id), its job system and its host. A board that read and found nothing new, and a
board the host said had not changed, are not lines of their own: they are counted in the group's `read.groups` line.
Numbers are written as text: `night_log` keeps a number only for a key on its allow-list, and these keys are not on it.
"""

import logging
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db, night_log
from app.jobsearch import off_turn
from app.jobsearch.models import BoardRead
from app.timeutil import utc_now

AREA = "read"
#: Why a board was left unread, as `read.groups` counts them.
NOT_BEGUN_REASONS = ("rest", "stop", "timeup", "night_busy", "not_due", "browser", "no_terms", "quiet_hours", "busy")
REFUSED_KINDS = frozenset({"refused", "blocked", "robots"})
#: A slice line of the texts read is written at most once in this many seconds.
SLICE_EVERY = 300.0

_log = logging.getLogger(__name__)
_last: dict[str, float] = {}


def num(value: object) -> str | None:
    """A count as the text a line carries (`night_log` keeps a number only for allow-listed keys); None for none."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return str(int(value))  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return None


def secs(value: float | None) -> str | None:
    return None if value is None else f"{max(value, 0.0):.1f}"


def mix(counter: Counter | dict, limit: int = 10) -> str | None:
    """`a:3,b:1`: the biggest first, at most `limit` of them; None for an empty count."""
    items = sorted(((k, v) for k, v in counter.items() if v), key=lambda kv: (-kv[1], str(kv[0])))[:limit]
    return ",".join(f"{k}:{v}" for k, v in items) or None


def write(level: int, event: str, **fields: Any) -> None:
    """One night line under `app.night.read` at `level`. Never raises."""
    try:
        logging.getLogger(f"{night_log.LOGGER}.{AREA}").log(level, night_log.line(event, **fields))
    except Exception:
        _log.debug("a night line could not be written", exc_info=True)


def due(key: str, seconds: float = SLICE_EVERY, now: float | None = None) -> bool:
    """True the first time `key` is asked in `seconds` (and records it)."""
    at = time.monotonic() if now is None else now
    last = _last.get(key)
    if last is not None and at - last < seconds:
        return False
    _last[key] = at
    return True


def employer8(ident: object) -> str:
    return str(ident)[:8]


def host_of(url: str | None) -> str:
    return night_log.host_only(url or "") if url else ""


# --- the clock of one board's read ----------------------------------------------------------------------------------


@dataclass
class Clock:
    """When one board's read began, when it had its turn, and when it ended (monotonic seconds)."""

    began: float = field(default_factory=time.monotonic)
    got_turn: float | None = None
    ended: float | None = None
    share: float | None = None

    def turn(self) -> None:
        self.got_turn = time.monotonic()

    def stop(self) -> None:
        self.ended = time.monotonic()

    def waited(self) -> float | None:
        return None if self.got_turn is None else self.got_turn - self.began

    def read(self) -> float | None:
        return None if self.got_turn is None or self.ended is None else self.ended - self.got_turn

    def total(self) -> float | None:
        return None if self.ended is None else self.ended - self.began


# --- one refresh's boards -------------------------------------------------------------------------------------------


@dataclass
class _Group:
    total: int = 0
    read: int = 0
    unchanged: int = 0
    failed: int = 0
    new: int = 0
    requests: int = 0
    not_begun: Counter = field(default_factory=Counter)
    faults: Counter = field(default_factory=Counter)


@dataclass
class _Pending:
    group: str
    employer8: str
    system: str
    host: str
    reader: str
    name: str
    unchanged: bool
    truncated: bool
    cut: bool
    listed: int
    requests: int
    counts: dict
    mark: int
    clock: Clock | None
    error: str | None
    ident: Any = None


class Reads:
    """What one `refresh` tells of its boards. `begin` at the top of the loop over finished reads, `settle` once the
    board is saved (the loop's checkpoint), `lines` at the tail. Every method is safe to call: none raises."""

    def __init__(self, planned: dict[str, int] | None = None, placed: dict[Any, tuple[float | None, int]] | None = None,
                 day: date | None = None) -> None:
        self.groups: dict[str, _Group] = {}
        self.pending: _Pending | None = None
        #: Each board's days unread (None: never read) and place in its group's order, as the day's order drew it, and
        #: the owner's day: what a board's row in `js_board_reads` carries beside what its read found (3.0.0).
        self.placed = placed or {}
        self.day = day
        self.records: list[dict[str, Any]] = []
        for group, total in (planned or {}).items():
            self._of(group).total = total

    def _of(self, group: str) -> _Group:
        return self.groups.setdefault(group or "?", _Group())

    def not_begun(self, group: str, reason: str | None) -> None:
        try:
            self._of(group).not_begun[reason or "timeup"] += 1
        except Exception:
            _log.debug("not counted", exc_info=True)

    def begin(self, *, group: str, ident: object, name: str, system: str, host: str, reader: str, listing: Any,
              error: str | None, counts: dict, faults: list, clock: Clock | None, timed_out: bool) -> None:
        """A board's read has come back and is about to be saved: keep what its line will need."""
        try:
            self.pending = _Pending(
                group, employer8(ident), system, host, reader, name,
                bool(getattr(listing, "unchanged", False)), bool(getattr(listing, "truncated", False)),
                bool(getattr(listing, "truncated", False)) and timed_out,
                len(getattr(listing, "postings", None) or ()), int(getattr(listing, "requests", 0) or 0),
                dict(counts), len(faults), clock, error, ident)
        except Exception:
            self.pending = None
            _log.debug("a board's line was not begun", exc_info=True)

    def said(self, why: str) -> None:
        """The board's night was judged bad though its read answered (`recipes.judge_night`): its line says why, as no
        fault tells it (a fault would retire the recipe)."""
        if self.pending is not None and why:
            self.pending.error = self.pending.error or why

    def settle(self, counts: dict, faults: list) -> None:
        """The board is saved: write its line (when it is worth one) and count it in its group."""
        pending, self.pending = self.pending, None
        if pending is None:
            return
        try:
            self._settle(pending, counts, faults)
        except Exception:
            _log.debug("a board's line was not written", exc_info=True)

    def _settle(self, p: _Pending, counts: dict, faults: list) -> None:
        group = self._of(p.group)

        def moved(key: str) -> int:
            return int(counts.get(key, 0)) - int(p.counts.get(key, 0))

        if moved("unread"):  # the save met a busy moment: never noted as read, read again
            group.not_begun["busy"] += 1
            return

        def record(result: str) -> None:
            self._record(p, result, moved("new"), moved("closed"))

        told = faults[p.mark:]
        fault = told[0][1] if told else {}
        failed = bool(moved("failed") or told or p.error)
        why = str(fault.get("why") or p.error or "") or "no reason was recorded"
        kind = str(fault.get("kind") or "failed")
        fields: dict[str, Any] = {
            "employer8": p.employer8, "job_system": p.system, "host": p.host, "reader": p.reader,
            "unchanged": "yes" if p.unchanged else "no", "listed": num(p.listed), "new": num(moved("new")),
            "reopened": num(moved("reopened")), "closed": num(moved("closed")), "requests": num(p.requests or None),
            "turn_wait_s": secs(p.clock.waited() if p.clock else None),
            "read_s": secs(p.clock.read() if p.clock else None),
            "total_s": secs(p.clock.total() if p.clock else None),
            "share_s": secs(p.clock.share if p.clock else None)}
        group.requests += p.requests
        if failed:
            group.failed += 1
            group.faults[kind] += 1
            refused = kind in REFUSED_KINDS
            ended = "429" if "429" in why else "refused" if refused else "error"
            record("refused" if refused else "failed")
            write(logging.WARNING, "board.read", employer=p.name, result="refused" if refused else "failed",
                  kind=kind, why=why[:120], ended_by=ended, **fields)
            return
        if p.unchanged:
            group.read += 1
            group.unchanged += 1
            record("unchanged")
            if night_log.debug_on():  # the no-op share of the reads: a board the host said had not changed
                write(logging.INFO, "board.read", result="unchanged", ended_by="complete", **fields)
            return
        group.read += 1
        new = moved("new")
        group.new += new
        result = "cut" if p.cut else "truncated" if p.truncated else "ok"
        record(result)
        if result == "ok" and not new:
            if night_log.debug_on():  # a board that read whole and found nothing new: its line is for debug mode only
                write(logging.INFO, "board.read", result=result, ended_by="complete", **fields)
            return  # otherwise counted in its group's line
        write(logging.INFO, "board.read", result=result, ended_by="deadline" if p.cut else "complete", **fields)

    def _record(self, p: _Pending, result: str, new: int, closed: int) -> None:
        """One row for the board's read, kept for `save` (a board the day's order did not place has none)."""
        placed = self.placed.get(p.ident)
        if placed is None or self.day is None:
            return
        ended = utc_now()
        total = p.clock.total() if p.clock else None
        self.records.append({
            "employer_id": p.ident, "job_system": p.group, "owner_day": self.day, "result": result,
            "started_at": ended - timedelta(seconds=total or 0.0), "ended_at": ended, "listed": p.listed,
            "new": max(new, 0), "closed": max(closed, 0), "read_s": p.clock.read() if p.clock else None,
            "turn_wait_s": p.clock.waited() if p.clock else None, "days_unread": placed[0], "position": placed[1]})

    def take(self) -> list[dict[str, Any]]:
        """The rows kept since the last call, handed over once."""
        out, self.records = self.records, []
        return out

    def lines(self, ended_by: str = "complete") -> None:
        """One `read.groups` line per job system the read was asked to read."""
        for name, g in sorted(self.groups.items()):
            try:
                begun = g.read + g.failed
                if not (g.total or begun or g.not_begun):
                    continue
                late = bool(g.not_begun.get("timeup"))
                ended = ("deadline" if late else "rested" if g.not_begun.get("rest") else
                         "stopped" if g.not_begun.get("stop") else ended_by)
                write(logging.INFO, "read.groups", job_system=name, boards=num(max(g.total, begun)),
                      read=num(g.read), unchanged=num(g.unchanged), failed=num(g.failed), new=num(g.new),
                      requests=num(g.requests or None), not_begun=mix(g.not_begun), faults=mix(g.faults),
                      ended_by=ended)
            except Exception:
                _log.debug("a group line was not written", exc_info=True)


async def seats(session: AsyncSession, owner: str, day: date) -> Counter[str]:
    """The places already taken today in each group's order: the boards of a job system already recorded for the owner's
    day. A later block, a read taken up after a restart or an `only` read goes on after them, not from 0 again."""
    await db.release_if_free(session)  # what is written so far is saved, so the count below can be read apart
    async with off_turn.reading(session, apart=True) as reader:  # a read, apart from the writer's turn
        return Counter(dict((await reader.execute(
            select(BoardRead.job_system, func.count(func.distinct(BoardRead.employer_id))).where(
                BoardRead.owner == owner, BoardRead.owner_day == day).group_by(BoardRead.job_system))).all()))


async def save(session: AsyncSession, owner: str, rows: list[dict[str, Any]]) -> None:
    """Add the boards' rows to `session` (flushed in a savepoint of their own). A record is a measure: a failure here is
    logged and dropped, never the board's save or the read."""
    if not rows:
        return
    try:
        async with session.begin_nested():
            session.add_all(BoardRead(owner=owner, **row) for row in rows)
            await session.flush()
    except Exception:
        _log.warning("%d board reads were not recorded", len(rows), exc_info=True)


# --- the texts ------------------------------------------------------------------------------------------------------


def texts_slice(*, filled: int, by_reader: Counter, left: int) -> None:
    """A slice of the descriptions read, only when it filled something and at most once in five minutes."""
    if filled > 0 and due("texts.slice"):
        write(logging.INFO, "texts.slice", filled=num(filled), by_reader=mix(by_reader), left=num(left))


def texts_first(*, owed: int, filled: int, by_reader: Counter, unfilled: Counter, left: int, ended_by: str,
                why: Counter | None = None) -> None:
    """What the texts read beside the night's boards, ahead of each job system's next board turn, came to (the step
    after the boards says its own `texts.end`)."""
    write(logging.INFO, "texts.first", owed=num(owed), filled=num(filled), by_reader=mix(by_reader), left=num(left),
          unfilled=mix(unfilled), why=mix(why or {}), ended_by=ended_by)


def texts_end(*, owed: int, filled: int, by_reader: Counter, unfilled: Counter, left: int, ended_by: str,
              rereads: int = 0, why: Counter | None = None, begun: int | None = None) -> None:
    """The step after the boards' end line. `rereads` is how many of the `owed` already hold text and are read again
    because their list said they changed (the rest were never read). `why` counts the unfilled by job system and one
    word (`<system>:<reason>`); `begun` is how many texts the step began to read (0 when its deadline was already past
    as it started)."""
    write(logging.INFO, "texts.end", owed=num(owed), rereads=num(rereads), begun=num(begun), filled=num(filled),
          by_reader=mix(by_reader), left=num(left), unfilled=mix(unfilled), why=mix(why or {}), ended_by=ended_by)
