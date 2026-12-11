"""Figure `funnel` (docs/PRD.md path 50.5, G10): what moved through the stages on the day. Door only.

From the stage moves of the day window: the roles that entered each stage, the roles that left each, the median days a
role had sat in the stage it left, the roles lost to the age gate (the gate named AGE, or the freshness dial's own
line, which is stored under the gate RULE: the owner, 2026-12-08), how many of the found roles were kept and how many
reached each ranked stage, and the open roles whose last move is over `STALLED_DAYS` old at the window's end. It reads
the moves and roles on a reader session, takes no turn and writes nothing; a day with no move says nothing.
"""

from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from datetime import timedelta
from statistics import median

from sqlalchemy import func, or_, select

from app import db
from app.jobsearch import stages
from app.jobsearch.figures import Figure, register
from app.jobsearch.gating import age_out
from app.jobsearch.models import Opportunity, StageMove
from app.jobsearch.profile import store as profile_store
from app.jobsearch.states import StopGate

#: How long an open role may sit in its stage before it counts as stalled; a constant, not a setting.
STALLED_DAYS = 7

_SECONDS_PER_DAY = 86400.0


async def _days_in_stage(session, owner: str, left: list[StageMove]) -> dict[str, list[float]]:
    """For each exit, the days since the role's latest earlier move into the stage it left (an exit with no such
    recorded move has no figure)."""
    roles = {m.role_id for m in left}
    if not roles:
        return {}
    earlier = defaultdict(list)
    for role_id, to, at in await session.execute(select(StageMove.role_id, StageMove.to_status, StageMove.at).where(
            StageMove.owner == owner, db.among(StageMove.role_id, roles))):
        earlier[(role_id, to)].append(at)
    days: dict[str, list[float]] = defaultdict(list)
    for m in left:
        if m.from_status is None:
            continue
        before = [at for at in earlier[(m.role_id, m.from_status)] if at < m.at]
        if before:
            days[m.from_status].append((m.at - max(before)).total_seconds() / _SECONDS_PER_DAY)
    return days


async def _lost_to_age(session, owner: str, closed: set[uuid.UUID]) -> int:
    if not closed:
        return 0
    profile = await profile_store.current(session, owner)
    lines = {g.id for g in profile.gates.other if age_out.is_age_line(g)}
    by_line = Opportunity.screened_out_gate_id.in_(sorted(lines))
    return int(await session.scalar(select(func.count()).select_from(Opportunity).where(
        Opportunity.owner == owner, db.among(Opportunity.id, closed),
        or_(Opportunity.screened_out_by == StopGate.AGE.value, by_line))) or 0)


def _stalled_statement(owner: str, end):
    """The open roles whose last move is over `STALLED_DAYS` old at `end`, counted by stage: a role is stalled when it
    has a move and none at or after the cutoff. Two probes of the role's own moves (`ix_js_stage_moves_role_at`) for
    each open role, not the newest move of every role the owner ever had (which read and sorted every move)."""
    cutoff = end - timedelta(days=STALLED_DAYS)
    moves = select(StageMove.id).where(StageMove.role_id == Opportunity.id, StageMove.owner == owner)
    return (select(Opportunity.status, func.count()).where(
        Opportunity.owner == owner, Opportunity.status.in_(stages.OPEN), moves.exists(),
        ~moves.where(StageMove.at >= cutoff).exists()).group_by(Opportunity.status))


async def _stalled(session, owner: str, end) -> dict[str, int]:
    return {status: int(n) for status, n in await session.execute(_stalled_statement(owner, end))}


@register("funnel")
async def section(session, owner, day, start, end) -> Figure | None:
    moves = list(await session.scalars(select(StageMove).where(
        StageMove.owner == owner, StageMove.at >= start, StageMove.at < end)))
    if not moves:
        return None
    entered = Counter(m.to_status for m in moves)
    left_moves = [m for m in moves if m.from_status]
    left = Counter(m.from_status for m in left_moves)
    days = await _days_in_stage(session, owner, left_moves)
    closed = {m.role_id for m in moves if m.to_status == stages.GATED_OUT}
    kept = sum(1 for m in moves if not m.from_status and m.to_status != stages.GATED_OUT)
    return Figure(door={
        "entered": dict(entered),
        "left": dict(left),
        "median_days_in_stage": {status: round(median(v), 1) for status, v in days.items()},
        "lost_to_age": await _lost_to_age(session, owner, closed),
        "stalled": await _stalled(session, owner, end),
        "stalled_after_days": STALLED_DAYS,
        "converted": {"kept": kept, "first_impression": entered[stages.FIRST_IMPRESSION],
                      "second_impression": entered[stages.SECOND_IMPRESSION],
                      "ready": entered[stages.READY_TO_LAUNCH], "applied": entered[stages.APPLIED]},
    })
