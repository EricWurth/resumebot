"""What a mission run did, as numbers (docs/PRD.md 25.10): how long it ran, how many items it did, how many pages it
loaded, what Claude cost and whether it sat idle, so nobody reads a sentence to know. Worked out once, when the run
closes (`stamp`, kept in `started["counts"]`: no column, no migration), and for a run closed before that, on read
(`counts_of`, which writes nothing).

Items are the kind's own count, a pure table (`items_of`). Page loads are the browser's attempts of the run's session
(its tries that loaded something), or the board read's feed requests and the attempts inside its window; a kind that
loads no page says None. Dollars are what the run's session cost (`AgentSpend.session_id` is the runner's session id,
which the browser run keeps as `started["session_id"]`), or, for a run with no session of its own, what its kind's
sessions cost inside its window; a kind that uses no Claude says None. Idle is a run that closed done with no item and
no page loaded (a session open for an hour that handed nothing back)."""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobsearch.missions import record
from app.jobsearch.models import AgentSpend, BrowserAttempt, MissionRun
from app.timeutil import aware, utc_now

COUNTS = "counts"
#: The session kinds a mission group's runs are stored under, where the group's name is not the only one: the scout's
#: sessions are the group `search` but their spend is kept under `scout` (2.54.4).
SPEND_KINDS = {"search": ("search", "scout")}


def _count(value: object) -> int:
    return len(value) if isinstance(value, list) else int(value) if isinstance(value, int | float) else 0


def items_of(key: str, started: dict) -> int:
    """How many items the run did, by its kind's own count."""
    if key == record.BROWSER:
        return _count(started.get("items"))
    if key == record.READ:
        return _count(started.get("seen"))
    return _count(started.get("done"))


def seconds_of(entry: MissionRun) -> int | None:
    """How long the run went, in seconds; None while it runs."""
    began, ended = aware(entry.started_at), aware(entry.ended_at)
    if entry.outcome == "running" or began is None or ended is None:
        return None
    return max(int((ended - began).total_seconds()), 0)


async def _attempts(session: AsyncSession, entry: MissionRun, session_id: str | None) -> int:
    where = [BrowserAttempt.owner == entry.owner, BrowserAttempt.outcome != "no_result"]
    if session_id:
        where.append(BrowserAttempt.session_id == session_id)
    else:
        end = aware(entry.ended_at) or utc_now()
        where += [BrowserAttempt.at >= aware(entry.started_at), BrowserAttempt.at <= end]
    return int(await session.scalar(select(func.count()).select_from(BrowserAttempt).where(*where)) or 0)


async def _usd(session: AsyncSession, entry: MissionRun, group: str, session_id: str | None) -> float:
    where = [AgentSpend.owner == entry.owner]
    if session_id:
        where.append(AgentSpend.session_id == session_id)
    else:
        end = aware(entry.ended_at) or utc_now()
        where += [AgentSpend.kind.in_(SPEND_KINDS.get(group, (group,))),
                  AgentSpend.at >= aware(entry.started_at), AgentSpend.at <= end]
    return round(float(await session.scalar(select(func.coalesce(func.sum(AgentSpend.cost_usd), 0.0)).where(*where))
                       or 0.0), 4)


async def counts_of(session: AsyncSession, entry: MissionRun, key: str) -> dict:
    """The run's numbers: {seconds, items, page_loads, usd, idle}. Reads only."""
    from app.jobsearch.missions.core import kind_of  # core imports this module

    started = entry.started or {}
    sid = started.get("session_id") if isinstance(started.get("session_id"), str) else None
    items = items_of(key, started)
    page_loads: int | None = None
    if key == record.BROWSER:
        page_loads = await _attempts(session, entry, sid) if sid else 0
    elif key == record.READ:
        fed = started.get("board_feed") or {}
        page_loads = _count(fed.get("requests")) + await _attempts(session, entry, None)
    kind = kind_of(key)
    group = kind.group if kind is not None else None
    usd = await _usd(session, entry, group, sid) if group else None
    return {"seconds": seconds_of(entry), "items": items, "page_loads": page_loads, "usd": usd,
            "idle": items == 0 and page_loads in (0, None) and entry.outcome == "done"}


async def stamp(session: AsyncSession, entry: MissionRun, key: str) -> None:
    """Keep the run's numbers on it, once, when it has closed; a run that is going or already holds them is left."""
    started = entry.started or {}
    if entry.outcome == "running" or COUNTS in started:
        return
    entry.started = {**started, COUNTS: await counts_of(session, entry, key)}


async def of_run(session: AsyncSession, entry: MissionRun, key: str) -> dict:
    """What a read shows: the kept numbers, or (a run closed before they were kept, or one still going) worked out now
    and written nowhere."""
    kept = (entry.started or {}).get(COUNTS)
    if isinstance(kept, dict):
        return kept
    return await counts_of(session, entry, key)
