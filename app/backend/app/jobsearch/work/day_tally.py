"""The day's running numbers, kept across an engine restart (the owner, 2026-12-02: the 2.51.0 measures; docs/PRD.md
28.8c). Before this, a day's counters lived only in process memory (`fetch/traffic.py`), so a restart lost them. The
engine adds to the tally in memory, synchronously and without ever raising or touching the database (`add`, `top`,
`member`), and `flush` merges what is pending into one engine fact a day, `tally:<yyyy-mm-dd>`, in one short writer
transaction with no network inside it (`facts.py`: read then write is safe between the two programs).

The fact's text is JSON: `{"sums": {name: number}, "maxes": {name: number}, "sets": {name: [item, ...]}, "first_at",
"last_flush"}`. A sum is added to what is stored, a max keeps the larger, a set is a union (each set holds at most
`SET_LIMIT` items). A day is the owner's calendar day (`hours.day_of`), never a search day.

Only the engine flushes (`handlers.tick_minute`, and the engine's stop). The page program never does, so what the owner
starts there is not tallied. A flush that fails keeps what it carried for the next minute; one with nothing pending
takes no writer's turn. The fact is not in `facts.FORGOTTEN_PREFIXES`: the window, the night's left list and the door
read yesterday's tally, so nothing here ages out."""

import json
import logging
from datetime import UTC, date, datetime

from app import db
from app.jobsearch import facts

log = logging.getLogger(__name__)

SET_LIMIT = 2000
PREFIX = "tally:"

_sums: dict[date, dict[str, float]] = {}
_maxes: dict[date, dict[str, float]] = {}
_sets: dict[date, dict[str, set]] = {}
_first: dict[date, str] = {}


def key_of(day: date) -> str:
    """The engine fact's key for a day."""
    return f"{PREFIX}{day.isoformat()}"


def reset() -> None:
    """Forget everything pending (the tests use it, and a restart does it by being a new process)."""
    _sums.clear()
    _maxes.clear()
    _sets.clear()
    _first.clear()


def _touch(day: date) -> None:
    _first.setdefault(day, datetime.now(UTC).isoformat())


def add(day: date, name: str, amount: float = 1) -> None:
    """Add `amount` to the day's sum `name`. Never raises."""
    try:
        _touch(day)
        bucket = _sums.setdefault(day, {})
        bucket[name] = bucket.get(name, 0) + amount
    except Exception:  # a count that fails says nothing and changes nothing
        log.debug("day tally add failed", exc_info=True)


def top(day: date, name: str, value: float) -> None:
    """Keep the larger of `value` and the day's max `name`. Never raises."""
    try:
        _touch(day)
        bucket = _maxes.setdefault(day, {})
        bucket[name] = max(bucket.get(name, value), value)
    except Exception:
        log.debug("day tally top failed", exc_info=True)


def member(day: date, name: str, item: str) -> None:
    """Put `item` in the day's set `name` (at most `SET_LIMIT` items; more are not kept). Never raises."""
    try:
        _touch(day)
        bucket = _sets.setdefault(day, {}).setdefault(name, set())
        if len(bucket) < SET_LIMIT:
            bucket.add(str(item))
    except Exception:
        log.debug("day tally member failed", exc_info=True)


def _pending_days() -> set[date]:
    return ({d for d, v in _sums.items() if v} | {d for d, v in _maxes.items() if v}
            | {d for d, v in _sets.items() if any(v.values())})


def _take(day: date) -> dict:
    """Move the day's pending part out of memory and return it."""
    return {"sums": _sums.pop(day, {}), "maxes": _maxes.pop(day, {}), "sets": _sets.pop(day, {}),
            "first_at": _first.pop(day, None)}


def _put_back(day: date, part: dict) -> None:
    """A flush that did not land: its part is merged into whatever was added meanwhile."""
    for name, amount in part["sums"].items():
        bucket = _sums.setdefault(day, {})
        bucket[name] = bucket.get(name, 0) + amount
    for name, value in part["maxes"].items():
        bucket = _maxes.setdefault(day, {})
        bucket[name] = max(bucket[name], value) if name in bucket else value
    for name, items in part["sets"].items():
        bucket = _sets.setdefault(day, {}).setdefault(name, set())
        for item in sorted(items):
            if len(bucket) < SET_LIMIT:
                bucket.add(item)
    first = part["first_at"]
    if first:
        _first[day] = min(first, _first.get(day) or first)


def _merge(stored: dict, part: dict) -> dict:
    """The stored tally with a pending part folded in."""
    sums = dict(stored.get("sums") or {})
    for name, amount in part["sums"].items():
        sums[name] = sums.get(name, 0) + amount
    maxes = dict(stored.get("maxes") or {})
    for name, value in part["maxes"].items():
        maxes[name] = max(maxes.get(name, value), value)
    sets = {name: list(items) for name, items in (stored.get("sets") or {}).items()}
    for name, items in part["sets"].items():
        sets[name] = sorted(set(sets.get(name, [])) | set(items))[:SET_LIMIT]
    return {"sums": sums, "maxes": maxes, "sets": sets,
            "first_at": stored.get("first_at") or part["first_at"], "last_flush": stored.get("last_flush")}


def _load(text: str | None) -> dict:
    try:
        got = json.loads(text) if text else {}
    except ValueError:
        got = {}
    return got if isinstance(got, dict) else {}


def _peek(day: date) -> dict:
    return {"sums": dict(_sums.get(day, {})), "maxes": dict(_maxes.get(day, {})),
            "sets": {n: set(i) for n, i in _sets.get(day, {}).items()}, "first_at": _first.get(day)}


async def flush(owner: str, day: date | None = None) -> None:
    """Merge what is pending (for `day`, or for every day, the oldest first) into the day's fact: one short writer
    transaction a day. A failure puts that day's part back, then raises; nothing pending takes no turn."""
    pending = _pending_days()
    for each in sorted(pending) if day is None else ([day] if day in pending else []):
        part = _take(each)
        try:
            async with db.session_factory()() as session:
                stored = _load(await facts.get(session, owner, key_of(each)))
                merged = _merge(stored, part)
                merged["last_flush"] = datetime.now(UTC).isoformat()
                await facts.put(session, owner, key_of(each), json.dumps(merged, sort_keys=True))
                await session.commit()
        except BaseException:
            _put_back(each, part)
            raise


async def read(session, owner: str, day: date) -> dict:
    """The day's tally: the stored fact with this process's unflushed part folded in. Always the five keys."""
    stored = _load(await facts.get(session, owner, key_of(day)))
    return _merge(stored, _peek(day))
