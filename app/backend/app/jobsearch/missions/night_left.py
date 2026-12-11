"""What the night left (the owner, 2026-12-02: the 2.51.0 measures; docs/PRD.md 28.8c): in numbers, what the day's read
owed and did, even when the read ended failed. The boards (sites) and the posting texts owed come from the day's
tally (`work/day_tally.py`: `owed:boards`, `done:boards`, `owed:texts`, `done:texts`, written as the read goes by
`postings/read_progress.py`, so a read cut short or failed has them), the texts still waiting now from the browser queue
(items of kind read) and the work queue (`role.details`), and the roles with no text (Followup needed and Landing
Zone, where a role without text waits) from the roles themselves.

`of` reads on a reader and takes no turn. A number the day never recorded is None, never a zero. What only the queues
now can say (the texts still waiting, the oldest of them, the roles with no text, the employers wanting a look) is
given for the owner's current day and says so (`live_as_of`, the moment it was read); for a past day it is None, and a
past day whose texts step never ran owes None (the queue's size now is not what that day owed; the owner, 2026-12-08).
`complete` is False (read the figures as "at least") when the day's tally began after its first read began, or when
there was no read."""

from datetime import UTC, date, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.jobsearch import stages
from app.jobsearch.employers import resolve
from app.jobsearch.missions import record
from app.jobsearch.models import BrowserItem, Mission, MissionRun, Opportunity, Todo
from app.jobsearch.postings import text
from app.jobsearch.work import day_tally, hours
from app.jobsearch.work.queue import topics
from app.timeutil import utc_now

OWED_BOARDS, DONE_BOARDS, OWED_TEXTS, DONE_TEXTS = "owed:boards", "done:boards", "owed:texts", "done:texts"


def _whole(value) -> int | None:
    return None if value is None else int(value)


async def _runs(session: AsyncSession, owner: str, day: date) -> list[MissionRun]:
    return list((await session.scalars(
        select(MissionRun).join(Mission, Mission.id == MissionRun.mission_id)
        .where(Mission.owner == owner, Mission.key == record.READ, MissionRun.started_at >= hours.day_start(day),
               MissionRun.started_at < hours.day_end(day)).order_by(MissionRun.started_at))).all())


async def _texts_waiting(session: AsyncSession, owner: str) -> tuple[int, datetime | None]:
    """The posting texts still to fetch now (waiting browser reads and waiting `role.details` to-dos) and when the
    oldest of them was asked for."""
    items = (await session.execute(select(func.count(BrowserItem.id), func.min(BrowserItem.created_at)).where(
        BrowserItem.owner == owner, BrowserItem.kind == "read", BrowserItem.state == "waiting"))).one()
    todos = (await session.execute(select(func.count(Todo.id), func.min(Todo.posted_at)).where(
        Todo.owner == owner, Todo.topic == topics.ROLE_DETAILS))).one()
    oldest = [at.replace(tzinfo=at.tzinfo or UTC) for at in (items[1], todos[1]) if at is not None]
    return int(items[0] or 0) + int(todos[0] or 0), min(oldest) if oldest else None


async def of(session: AsyncSession, owner: str, day: date, now: datetime | None = None) -> dict:
    """The day's `{boards: {owed, done, left}, texts: {owed, filled, left, oldest_owed_hours}, roles_without_text,
    employers: {wanting_look}, read_runs: [{run, outcome}], complete, live_as_of}`. `wanting_look` is how many employers
    still want a careers-page look now (`resolve.count_wanting_look`), None when the day recorded nothing. `left`,
    `oldest_owed_hours`, `roles_without_text` and `wanting_look` are the queues as they are now: they are given for the
    owner's current day (`live_as_of` is the moment) and are None for a past day."""
    now = now or utc_now()
    live = day >= hours.day_of(now)
    waiting, oldest, without, wanting = None, None, None, None
    async with db.read_session_factory()() as reader:
        tally = await day_tally.read(reader, owner, day)
        runs = await _runs(reader, owner, day)
        if live:
            waiting, oldest = await _texts_waiting(reader, owner)
            without = int(await reader.scalar(select(func.count(Opportunity.id)).where(
                Opportunity.owner == owner, Opportunity.status.in_((stages.FOLLOWUP_NEEDED, stages.LANDING_ZONE)),
                ~text.role_has_text_sql())) or 0)
            wanting = await resolve.count_wanting_look(reader, owner) if _first_at(tally) is not None else None
    maxes, sums = tally.get("maxes") or {}, tally.get("sums") or {}
    owed_boards, done_boards = _whole(maxes.get(OWED_BOARDS)), _whole(sums.get(DONE_BOARDS))
    boards = {"owed": owed_boards, "done": done_boards,
              "left": None if owed_boards is None else max(0, owed_boards - (done_boards or 0))}
    owed_texts, filled = _whole(maxes.get(OWED_TEXTS)), _whole(sums.get(DONE_TEXTS))
    if live and owed_texts is None and (runs or filled):
        # the texts step never ran: what is waiting is what was owed. Texts the browser queue filled (Follow up's
        # items, a session's reads: `done:texts` from `browser/handback.py`) count as filled and as owed too, so
        # filled never exceeds owed here.
        owed_texts, filled = (waiting or 0) + (filled or 0), filled or 0
    if owed_texts is not None and filled is not None and filled > owed_texts:
        owed_texts = filled  # the queue filled texts beyond what the read step owed: what was filled was owed
    texts = {"owed": owed_texts, "filled": filled if owed_texts is not None or not live else None, "left": waiting,
             "oldest_owed_hours": None if oldest is None else round((now - oldest).total_seconds() / 3600, 1)}
    began = _first_at(tally)
    complete = bool(runs) and began is not None and began <= runs[0].started_at.astimezone(UTC)
    return {"boards": boards, "texts": texts, "roles_without_text": without,
            "live_as_of": now.isoformat() if live else None, "employers": {"wanting_look": wanting},
            "read_runs": [{"run": record.short(r.id), "outcome": r.outcome} for r in runs], "complete": complete}


def _first_at(tally: dict) -> datetime | None:
    try:
        return datetime.fromisoformat(tally["first_at"]).astimezone(UTC)
    except (KeyError, TypeError, ValueError):
        return None
