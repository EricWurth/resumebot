"""Figure `owner_waits`: how long the owner waits (docs/PRD.md path 50.5, G15). Door only: no screen reads it.

Three waits, each from records that exist: minutes from adding a job to its text and to its score (the role's own
stamps and the first stage move into a ranked stage); seconds from a parse or a check click to its result (the job
rows); and seconds an engine ask takes to answer (the day's tally, `engine_asks.answer`). A wait nothing recorded is
absent, and the figure is None when the day holds none of them (never an invented zero)."""

import statistics
from datetime import date, datetime

from sqlalchemy import select

from app.jobsearch import stages
from app.jobsearch.figures import Figure, register
from app.jobsearch.models import ORIGIN_OWNER, CheckJob, Opportunity, ParseJob, StageMove
from app.jobsearch.work import day_tally


def _seconds(spans: list[float]) -> dict | None:
    if not spans:
        return None
    return {"median": round(statistics.median(spans), 1), "max": round(max(spans), 1), "n": len(spans)}


async def _added_jobs(session, owner: str, start: datetime, end: datetime) -> dict | None:
    roles = (await session.execute(select(Opportunity.id, Opportunity.created_at, Opportunity.description_at).where(
        Opportunity.owner == owner, Opportunity.origin == ORIGIN_OWNER,
        Opportunity.created_at >= start, Opportunity.created_at < end))).all()
    if not roles:
        return None
    first_scored: dict = {}
    moves = await session.execute(select(StageMove.role_id, StageMove.at).where(
        StageMove.owner == owner, StageMove.role_id.in_([r.id for r in roles]),
        StageMove.to_status.in_(stages.RANKED_LIST)).order_by(StageMove.at))
    for role_id, at in moves:
        first_scored.setdefault(role_id, at)
    to_text = [(r.description_at - r.created_at).total_seconds() / 60 for r in roles if r.description_at]
    to_score = [(first_scored[r.id] - r.created_at).total_seconds() / 60 for r in roles if r.id in first_scored]
    out: dict = {"n": len(roles)}
    if to_text:
        out["median_minutes_to_text"] = round(statistics.median(to_text), 1)
    if to_score:
        out["median_minutes_to_score"] = round(statistics.median(to_score), 1)
    return out


async def _job_seconds(session, model, owner: str, start: datetime, end: datetime) -> dict | None:
    rows = (await session.execute(select(model.created_at, model.finished_at).where(
        model.owner == owner, model.created_at >= start, model.created_at < end,
        model.finished_at.is_not(None)))).all()
    return _seconds([(done - made).total_seconds() for made, done in rows])


def _asks(tally: dict) -> dict | None:
    out: dict = {}
    for key, count in tally["sums"].items():
        if not (key.startswith("ask:") and key.endswith(":n")) or not count:
            continue
        name = key[len("ask:"):-len(":n")]
        total = tally["sums"].get(f"ask:{name}:seconds", 0)
        out[name] = {"n": int(count), "mean_s": round(total / count, 1),
                     "max_s": round(tally["maxes"].get(f"ask:{name}:max_s", 0), 1)}
    return dict(sorted(out.items())) or None


@register("owner_waits")
async def section(session, owner: str, day: date, start: datetime, end: datetime) -> Figure | None:
    tally = await day_tally.read(session, owner, day)
    door = {
        "added_job": await _added_jobs(session, owner, start, end),
        "parse_click_seconds": await _job_seconds(session, ParseJob, owner, start, end),
        "check_click_seconds": await _job_seconds(session, CheckJob, owner, start, end),
        "asks": _asks(tally),
    }
    door = {name: value for name, value in door.items() if value is not None}
    return Figure(door=door) if door else None


